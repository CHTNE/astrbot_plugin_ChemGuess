import os
import json
import datetime
import asyncio

from astrbot.api.star import Context, Star, register
from astrbot.api.event import filter, AstrMessageEvent
import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig
from astrbot.api import logger

from astrbot.core.utils.session_waiter import (
    session_waiter,
    SessionController,
    SessionFilter
)

DATA_DIR = "data/plugins/astrbot_plugin_chemguess"

WORDS_FILE = f"{DATA_DIR}/words.json"
TODAY_FILE = f"{DATA_DIR}/today.json"
SCORES_FILE = f"{DATA_DIR}/scores.json"
SESSIONS_FILE = f"{DATA_DIR}/sessions.json"


def ensure():
    os.makedirs(DATA_DIR, exist_ok=True)
    for f, default in [
        (WORDS_FILE, []),
        (TODAY_FILE, {}),
        (SCORES_FILE, {}),
        (SESSIONS_FILE, {})
    ]:
        if not os.path.exists(f):
            with open(f, "w", encoding="utf8") as fp:
                json.dump(default, fp)


def load_json(p):
    with open(p, "r", encoding="utf8") as f:
        return json.load(f)


def save_json(p, d):
    with open(p, "w", encoding="utf8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)



class GroupFilter(SessionFilter):
            def filter(self, event: AstrMessageEvent) -> str:
                return event.get_group_id() if event.get_group_id() else event.unified_msg_origin


@register(
    "astrbot_plugin_chemguess",
    "CHTNE Chem Club",
    "猜化学物质游戏",
    "0.1.0"
)
class ChemGuessPlugin(Star):

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        ensure()
        self.config = config
        asyncio.create_task(self.daily_word_task())

    async def daily_word_task(self):
        if self.config.daily_generate:
            while True:
                now = datetime.datetime.now()
                next_midnight = (
                    now.replace(hour=0, minute=0, second=0, microsecond=0)
                    + datetime.timedelta(days=1)
                )
                await asyncio.sleep((next_midnight-now).total_seconds())
                await self.generate_daily_word()

    async def generate_daily_word(self):
        words = load_json(WORDS_FILE)
        provider_id = str(self.config.provider)
        prompt = f"""
                    生成一个比较常见的化学物质名称，不要重复。已使用:{words}。只输出一个名称。有机无机、单质化合物、固体液体气体均可，和之前的不需要有关联
                    """
        resp = await self.context.llm_generate(
            chat_provider_id=provider_id,
            prompt=prompt
        )

        word = resp.completion_text.strip()
        words.append(word)
        save_json(WORDS_FILE, words)
        save_json(TODAY_FILE, {"word": word})

    def today_word(self):
        return load_json(TODAY_FILE).get("word")

    async def call_llm(self,event:AstrMessageEvent,prompt):
        provider_id = str(self.config.provider)
        system_prompt = str(self._get_persona_system_prompt(event))
        final_prompt = system_prompt + "\n\n现在你接到了下面的任务：" + prompt

        resp = await self.context.llm_generate(
            chat_provider_id=provider_id,
            prompt=final_prompt
        )

        return resp.completion_text
    
    async def _get_persona_system_prompt(self, event: AstrMessageEvent) -> str:
        """获取当前对话的人格系统提示词"""
        try:
            persona_mgr = self.context.persona_manager

            # 获取当前对话，尝试拿到会话绑定的 persona_id
            curr_cid = await self.context.conversation_manager.get_curr_conversation_id(event.unified_msg_origin)
            persona_id: str | None = None
            if curr_cid:
                conversation = await self.context.conversation_manager.get_conversation(event.unified_msg_origin, curr_cid)
                if conversation:
                    persona_id = conversation.persona_id

            # 用户显式取消人格
            if persona_id == "[%None]":
                return ""

            if persona_id:
                # 直接通过 PersonaManager 查询数据库
                try:
                    persona = await persona_mgr.get_persona(persona_id)
                    return persona.system_prompt or ""
                except ValueError:
                    logger.debug(f"未找到人格 {persona_id}，回退到默认人格")

            # 无 persona_id 或查询失败，使用默认人格
            default_persona = await persona_mgr.get_default_persona_v3(event.unified_msg_origin)
            return default_persona.get("prompt", "")

        except Exception as e:
            logger.debug(f"获取人格系统提示词失败: {e}")
            return ""

    @filter.command("chemguess")
    async def chemguess(self, event: AstrMessageEvent, action: str=''):

        if action != "start":            
            if action == "generate":
                await self.generate_daily_word()
                yield event.plain_result("已生成词汇")
                return
            else:
                yield event.plain_result("请使用 /chemguess start")
                return

        yield event.plain_result("游戏开始！输入 do/tip/guess/stop")


        @session_waiter(timeout=600,record_history_chains=True)
        async def waiter(controller: SessionController, event: AstrMessageEvent):
            msg = event.message_str.strip()
            sessions = load_json(SESSIONS_FILE)
            sid = event.session_id
            sessions.setdefault(sid, {
                "steps": [],
                "tips": 0
            })

            if msg.startswith("stop"):
                await event.send(event.plain_result("已停止化学物质猜测"))
                controller.stop()
                return

            if msg.startswith("do"):
                op = msg[2:].strip()
                word = self.today_word()
                prompt = f"""
                        真实物质:
                        {word}
                        实验操作:
                        {op}
                        一两句话描述实验现象，但不要说出来该物质是什么，也不要说实验操作以外的东西，不要说太多，如果操作与实验无关提示用户操作与实验无关。一定不要说出来物质是什么
                        """
                resp = await self.call_llm(event,prompt)
                sessions[sid]["steps"].append({
                    "type":"op",
                    "content":op
                })
                sessions[sid]["steps"].append({
                    "type":"result",
                    "content":resp
                })
                save_json(SESSIONS_FILE, sessions)
                await event.send(event.plain_result(resp))
                controller.keep(timeout=600, reset_timeout=True)
                return

            if msg.startswith("tip"):
                word = self.today_word()
                prompt = f"""
                            真实物质:
                            {word}
                            给一个一两句话提示，可以是物质的某一个性质、某一个结构特点，不要说太多，不要说太详细
                            不要直接说答案
                            """

                resp = await self.call_llm(event,prompt)
                sessions[sid]["tips"] += 1
                save_json(SESSIONS_FILE, sessions)
                await event.send(event.plain_result(resp))
                controller.keep(timeout=600, reset_timeout=True)
                return

            if msg.startswith("guess"):
                guess = msg[5:].strip()
                word = self.today_word()
                prompt = f"""
                        真实答案:
                        {word}
                        玩家猜测:
                        {guess}
                        输出:
                        {{"success":true/false}}
                        只要输出json。你认为正确即可
                        """
                resp = await self.call_llm(event,prompt)
                try:
                    js = resp.split("\n")[0]
                    r = json.loads(js)
                    if r["success"]:
                        scores = load_json(SCORES_FILE)
                        sid = event.session_id
                        uid = event.get_sender_id()
                        score = 5 - min(sessions[sid]["tips"],3)
                        scores.setdefault(sid, {})
                        scores[sid].setdefault(uid,0)
                        scores[sid][uid] += score
                        save_json(SCORES_FILE, scores)
                        await event.send(
                            event.plain_result(
                                f"回答正确！+{score}分"
                            )
                        )
                        controller.stop()
                        return
                    else:
                        await event.send(event.plain_result("猜测不对，再猜一下试试吧"))
                        return
                except:
                    pass

                controller.keep(timeout=600, reset_timeout=True)

        try:
            await waiter(event, session_filter=GroupFilter())
        except TimeoutError:
            yield event.plain_result("游戏超时结束")
        finally:
            event.stop_event()

    @filter.command("chemguess_rank")
    async def rank(self, event: AstrMessageEvent):
        scores = load_json(SCORES_FILE)
        sid = event.session_id
        if sid not in scores:
            yield event.plain_result("暂无积分")
            return

        ranking = sorted(
            scores[sid].items(),
            key=lambda x: x[1],
            reverse=True
        )

        text = "积分榜\n"
        for uid, s in ranking[:10]:
            text += f"{uid}: {s}\n"
        yield event.plain_result(text)
