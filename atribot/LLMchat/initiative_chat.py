from logging import Logger
from typing import List, Optional

from atribot.core.atri_config import atriConfig
from atribot.core.cache.management_chat_example import ChatManager
from atribot.core.command.async_permissions_management import PermissionsManagement
from atribot.core.service_container import container
from atribot.core.type.bot_types import MessageEventEnvelope
from atribot.core.type.chat_types import GroupContext, LLMGroupChatCondition
from atribot.LLMchat.chat import GroupChat

DEFAULT_KEYWORD_TRIGGER: tuple[str, ...] = ("哈基莉", "atri-bot", "ATRI-bot")
"""`initiative_chat_keyword_trigger` 未配置时使用的内置主动聊天关键词
感觉可以后面加个命中统计什么的动态排序？
"""


def resolve_keyword_trigger(raw: object, log: Logger) -> List[str]:
    """把配置中的关键词列表规整成可用于匹配的字符串列表

    - 未配置(缺键 / None)回退内置默认词
    - 显式空数组：返回空列表，即关闭关键词触发
    - 类型不合法：告警并回退内置默认词，避免写错配置导致整段主动聊天逻辑失效

    Args:
        raw (object): 配置值（期望为字符串数组）
        log (Logger): 用于记录配置异常的日志器

    Returns:
        List[str]: 去除首尾空白后的关键词列表
    """
    if raw is None:
        return list(DEFAULT_KEYWORD_TRIGGER)
    if not isinstance(raw, list):
        log.warning(f"initiative_chat_keyword_trigger 应为字符串数组，已回退内置关键词：{raw!r}")
        return list(DEFAULT_KEYWORD_TRIGGER)
    return [item.strip() for item in raw if isinstance(item, str) and item.strip()]


class initiativeChat:
    """决定bot如何在合适的时机加入群聊天"""
    
    def __init__(self):
        self.log: Logger = container.get_by_type(Logger).getChild("InitChat")
        self.config = container.get_by_type(atriConfig)
        self.blacklist = container.get_by_type(PermissionsManagement).blacklist
        self.chat_manager = container.get_by_type(ChatManager)
        self.group_chat = container.get_by_type(GroupChat)
        self._keyword_trigger_list: List[str] = resolve_keyword_trigger(
            self.config.initiative_chat_keyword_trigger, self.log
        )
        """主动聊天关键词缓存，配置变更时由回调刷新（不在每次决策时重读配置）"""
        self.config.on_change("initiative_chat_keyword_trigger", self._on_keyword_config_changed)

    def _on_keyword_config_changed(self, raw: object) -> None:
        """`initiative_chat_keyword_trigger` 配置段变更回调：重建关键词缓存"""
        self._keyword_trigger_list = resolve_keyword_trigger(raw, self.log)
    
    async def decision(self, event: MessageEventEnvelope, group_context:GroupContext) -> bool:
        """决策是否应该发言"""
        # if not event.event.segments:
        #     return False

        # if not event.event.pure_text:#你不输入文本内容在那里@什么呢
        #     return False
        
        if group_context.time_window.get_recent_avg_interval(4) < 0.7:
            #如果消息间隔过低不考虑
            self.log.info(f"群{event.group_id}消息超过限制~不考虑回复")
            return False

        user_id: int = event.user_id
        group_id: int = event.group_id
        params: LLMGroupChatCondition = group_context.LLM_chat_decision_parameters

        #过滤
        if user_id in self.blacklist:
            await params.add_turns_since_last_llm()
            return False

        #被@检测
        if event.is_at:
            decision = await self._execute_reply(
                event, group_id, params,
                log_msg=f"Bot was @ed by user {user_id}, preparing to respond.",
                prompt="你现在被群里的人@到了，最好回复一下别人，除非你觉得不感兴趣或你在短时间连续发送了过多的消息或是面对多次重复或类似没有意义的输入,就选择静默不回复"
            )
            if decision:
                await params.update_trigger_user(user_id)
            return decision

        #要存在文本
        if event.event.pure_text:
            
            #追问检测
            if params.get_seconds_since_user_time() < 7 and user_id == params.last_trigger_user_id:#这个看起来不太对,好像包括了响应时间
                return await self._execute_reply(
                    event, group_id, params,
                    log_msg=f"User {user_id} follow-up detected, preparing to respond.",
                    prompt="尝试考虑用户在你回复后，是否下一句是想接着聊天的情况,你应观察是否应该进行回复,如果有人在追问你，或者话题没有说完，请你继续回复，不然就建议静默"
                )

            #活跃度限制
            if group_context.initiative_chat and self.get_bot_active_reference(group_context, 3) < 0.5:
                
                #关键词触发检测
                if value := self.find_first_match(event.event.pure_text, self._keyword_trigger_list):
                    decision = await self._execute_reply(
                        event, group_id, params,
                        log_msg=f"Keyword '{value}' triggered by user {user_id}, preparing to respond.",
                        prompt=f"现在群里触发了关键词:{value},你该考虑一下是否回复他的消息了,无关就保持沉默"
                    )
                    if decision:
                        await params.update_trigger_user(user_id)
                    return decision
                
                #"现在你的消息被引用，你需要好好想想要不要回复或是怎么回复"暂时不做
                #还有计算话题的相似度来判断是否回复的，语言转换成向量来判断相似度,来决定是否回复
                
                if self.roll_trigger_probability(group_context, params):
                    return await self._execute_reply(
                        event, group_id, params,
                        log_msg="Random trigger activated, preparing to respond.",
                        prompt="你现在要做的是观察上下文,简单判断一下群里情况,看看群里聊的是不是你感兴趣的.如果感兴趣可以尝试回复.但是不要提出问题，不知道就建议保持沉默.如果传入了图像是当前群里发送最新一条消息的所带或最新消息引用消息里的图像，这种情况下的消息都不是特意发送给你的,如果没有明确提到你就不是在说你，不要特意回复"
                        "推荐在群里当卖萌充当吉祥物。如果有一些事你可以表示一些看法，或是赞同别人的话，或是夸别人还有和群友一起复读一些话，回答一些你自己认为能完美解决的问题,不要打断或打扰到别人的聊天,不要在话中带上或问有什么需要帮忙,如果你看不懂建议就保持静默,不要频繁发言，尽量保持低调"
                    )

        await params.add_turns_since_last_llm()
        return False
    
    
    async def _execute_reply(
        self, 
        event: MessageEventEnvelope, 
        group_id:int,  
        decision_params:LLMGroupChatCondition,
        log_msg:str, 
        prompt:str
    ) -> bool:
        """回复执行逻辑

        是否真正发起本轮由 ``GroupChat.step`` 提交轮次时按连续抢占上限判定；
        被拒绝(达到上限)时返回 False，并把本次消息计入未回复轮数。
        """
        async def _on_accepted() -> None:
            self.log.info(f"Group {group_id} {log_msg}")
            await decision_params.reset_turns_since_last_llm()

        accepted = await self.group_chat.step(
            event=event,
            group_id=group_id,
            prompt=prompt,
            on_accepted=_on_accepted,
        )
        if not accepted:
            await decision_params.add_turns_since_last_llm()
        return accepted
    
    @staticmethod
    def find_first_match(text: str, patterns: List[str]) -> Optional[str]:
        """
        在 text 中查找是否包含 patterns 中的任意一个子串（大小写不敏感）。
        找到第一个匹配的子串后立即返回该子串（配置中的原样写法），否则返回 None。
        
        参数:
            text (str): 要搜索的字符串
            patterns (List[str]): 要匹配的子串列表
        
        返回:
            Optional[str]: 第一个匹配的子串，或 None
        """
        folded = text.casefold()
        for pattern in patterns:
            if pattern.casefold() in folded:
                return pattern
        return None
    
    def roll_trigger_probability(self, group_context:GroupContext, decision_parameters:LLMGroupChatCondition) -> bool:
        """
        根据一些条件决定是否触发聊天
        """
        if (
            decision_parameters.turns_since_last_llm > 30 #距离的消息条数
            and 2 <= group_context.time_window.get() <= 30 #群活跃要在一个区间
            and decision_parameters.get_seconds_since_user_time() > 300 #回复时间冷却
            and decision_parameters.get_seconds_since_llm_time() > 120
        ):
            return True
        
        return False
    
    
    def get_bot_active_reference(self, group_context:GroupContext, bayesian_smoothing_correction:int = 1)->float:
        """获取指定群聊的人机消息占比的参考值

        Args:
            group_context (GroupContext): 群组上下文
            bayesian_smoothing_correction (int): 贝叶斯平滑修正值

        Returns:
            float: 在窗口时间内的bot消息和群总消息的大约比值
        """
        if total_msgs := group_context.time_window.get():
            return group_context.LLM_chat_decision_parameters.time_window.get() / (total_msgs + bayesian_smoothing_correction)
        
        return 0.0
