"""LLM JSON 提取、引号/语法修复、截断恢复与聊天 Action 分发归一化测试。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from atribot.common_utils.json_utils import extract_json_from_text
from atribot.LLMchat.chat import ChatBasics, GroupChat, PrivateChat


class _DummyLogger:
    def info(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    warning = error = debug = exception = info


class _DummyChatDispatcher:
    """最小化复用 ChatBasics._dispatch_response_texts 的测试桩。"""

    _dispatch_response_texts = ChatBasics._dispatch_response_texts

    def __init__(self) -> None:
        self.log = _DummyLogger()
        self.dispatched: list[tuple[str, dict[str, Any]]] = []
        self.decision_function = {
            "speak": self._on_speak,
            "silence": self._on_silence,
            "update": self._on_update,
        }

    async def _on_speak(self, action: dict[str, Any], _event: Any) -> None:
        self.dispatched.append(("speak", action))

    async def _on_silence(self, action: dict[str, Any], _event: Any) -> None:
        self.dispatched.append(("silence", action))

    async def _on_update(self, action: dict[str, Any], _event: Any) -> None:
        self.dispatched.append(("update", action))


def test_real_log_unescaped_quotes_and_emotion_brackets() -> None:
    """复现线上真实失败样本：内嵌未转义英文双引号 + 句首双引号 + [ponder] 表情标签不能被拆碎。"""
    sample = """```json
{
    "actions":[
        {
            "decision":"speak",
            "reason":"清风追问既然枯燥又不赚钱，到底是谁在干这类UV活，并以为学会功能就简单。该给出真实的分工现状（没有专职岗位，被摊进制作流程或外包）、说明真正难处不在按功能而在判断，并给一点关于隐性劳动的看法，最后落到提醒他手上不留把柄",
            "content":[
                "[CQ:at,qq=3290525172] 这个问题问得好呀。答案是：根本没有"排UV的工人"这一号人。[ponder] 它被摊进流程里——谁做的模型谁自己排，或者整包丢给外包。没有单独的岗位，也就没有单独的价钱。",
                ""会了功能就简单"这点你说对了一半。功能按一遍，一小时不到的事。真正难的是按之前那个判断：哪条缝该切开、哪两边对得上、哪里会被拉长、哪块要拆成几份。积木拼歪了没人骂你，UV排歪了，画上去的那张脸就会花。",
                "谁在干呢——外包厂里一天排几十张的年轻人，那是他们的饭碗；实习生干的也是这个；更多时候，就是雕完的人接着干。这也是它工资不高的理由：被算进"顺手的事"里，谁都不觉得该多给一份钱。",
                "不过这活最不公平的地方是——不出错没人夸，出了错满屏都看得见。世上大半的活都是这样的。所以我倒巴不得你把它做到没人能挑，不是为了老板，是为了将来有人挑刺的时候，你手上没把柄可捏。"
            ]
        }
    ]
}
```"""

    result = extract_json_from_text(sample)
    assert isinstance(result, dict)
    actions = result["actions"]
    assert len(actions) == 1
    action = actions[0]
    assert action["decision"] == "speak"
    content = action["content"]
    assert len(content) == 4
    assert all(isinstance(line, str) for line in content)
    assert '"排UV的工人"' in content[0]
    assert "[ponder]" in content[0]
    assert content[1].startswith('"会了功能就简单"这点你说对了一半。')
    assert '"顺手的事"' in content[2]


def test_single_quotes_and_python_dict_style() -> None:
    """支持单引号定界符、单双引号混用、Python True/False/None、无引号键名、注释与尾随逗号。"""
    sample = """思考完毕，输出如下：
```python
{
    # Python 风格输出
    'actions': [
        {
            'decision': 'speak',
            'reason': '测试单引号与"双引号"混用以及 it\\'s 转义',
            'content': [
                '第一句带"双引号"和[smile]标签',
                '第二句 it\\'s fine',
            ],
        },
        {
            decision: 'update', // 无引号 key + 行尾注释
            'reason': '更新状态',
            'user_id': 123456,
            'update_field': {'active': True, 'banned': False, 'remark': None,},
        },
    ],
}
```"""

    result = extract_json_from_text(sample)
    assert isinstance(result, dict)
    assert len(result["actions"]) == 2

    speak_act, update_act = result["actions"]
    assert speak_act["content"] == [
        '第一句带"双引号"和[smile]标签',
        "第二句 it's fine",
    ]
    assert update_act["decision"] == "update"
    assert update_act["update_field"] == {
        "active": True,
        "banned": False,
        "remark": None,
    }


def test_inline_mixed_single_and_double_quotes_with_unescaped_inner_quotes() -> None:
    """单行无换行混合单双引号定界符 + 字符串内同时含未转义单引号、未转义双引号与表情标签。"""
    sample_1 = (
        r"""{'actions': [{"decision": 'speak', 'reason': "混合'单引号'与\"双引号\"", """
        r""""content": ['外单内"双"和\'转义单\'', "外双内'单'和"裸双"[ponder]"]}]}"""
    )
    res_1 = extract_json_from_text(sample_1)
    assert isinstance(res_1, dict)
    assert res_1["actions"][0]["content"] == [
        '外单内"双"和\'转义单\'',
        '外双内\'单\'和"裸双"[ponder]',
    ]

    sample_2 = (
        r"""{"actions": [{'decision': "speak", "reason": '他说"没问题"，然后点了'确认'', """
        r"""'content': ["'单引号头'接"裸双引号"", '"双引号头"接\'转义单\'和'裸单'[smile]']}]}"""
    )
    res_2 = extract_json_from_text(sample_2)
    assert isinstance(res_2, dict)
    assert res_2["actions"][0]["reason"] == '他说"没问题"，然后点了\'确认\''
    assert res_2["actions"][0]["content"] == [
        '\'单引号头\'接"裸双引号"',
        '"双引号头"接\'转义单\'和\'裸单\'[smile]',
    ]


def test_double_encoded_json_string_unwrapping() -> None:
    """整个 JSON 被二次序列化为 str（含双层 json.dumps 或外层单引号字符串）时自动解包为 dict。"""
    payload = {"actions": [{"decision": "silence", "reason": "已经回复过了"}]}

    once_wrapped = json.dumps(json.dumps(payload, ensure_ascii=False), ensure_ascii=False)
    assert extract_json_from_text(once_wrapped) == payload

    fenced_wrapped = f"```json\n{once_wrapped}\n```"
    assert extract_json_from_text(fenced_wrapped) == payload

    single_quote_wrapped = repr('{"actions": [{"decision": "speak", "reason": "ok", "content": ["hi"]}]}\n')
    assert extract_json_from_text(single_quote_wrapped) == {
        "actions": [{"decision": "speak", "reason": "ok", "content": ["hi"]}]
    }


@pytest.mark.parametrize(
    ("raw", "expected_content", "expected_reason"),
    [
        # 同一数组字符串内出现 `, "`，不能误判为下一个数组元素
        (
            '{"actions": [{"decision": "speak", "reason": "r", "content": ["他说"你好", "再见"也没说", "第二句"]}]}',
            ['他说"你好", "再见"也没说', "第二句"],
            "r",
        ),
        # 字符串末尾紧邻内嵌右引号 `""`
        (
            '{"actions": [{"decision": "speak", "reason": "他说了句"你好"", "content": ["第一句是"排UV""]}]}',
            ['第一句是"排UV"'],
            '他说了句"你好"',
        ),
        # 字符串内方括号紧跟裸引号 `"[tag="val"] 后面还有话"`，不能误认 `]` 为数组结束
        (
            '{"actions": [{"decision": "speak", "reason": "r", "content": ["[tag="val"] 后面还有话", "第二句"]}]}',
            ['[tag="val"] 后面还有话', "第二句"],
            "r",
        ),
        # 对象属性值内含引号与冒号 `"他说"注意": 这里有问题"`
        (
            '{"actions": [{"reason": "他说"注意": 这里有问题", "decision": "speak", "content": ["ok"]}]}',
            ["ok"],
            '他说"注意": 这里有问题',
        ),
        # 非标准反斜杠转义（Windows 路径与正则）
        (
            r'{"actions": [{"decision": "speak", "reason": "路径 C:\Users\atri", "content": ["正则 \d+ 匹配"]}]}',
            [r"正则 \d+ 匹配"],
            r"路径 C:\Users\atri",
        ),
    ],
)
def test_adversarial_inner_quote_and_escape_cases(
    raw: str, expected_content: list[str], expected_reason: str
) -> None:
    result = extract_json_from_text(raw)
    assert isinstance(result, dict)
    act = result["actions"][0]
    assert act["reason"] == expected_reason
    assert act["content"] == expected_content


def test_truncated_json_recovery_with_single_and_inner_quotes() -> None:
    """max_tokens 截断恢复同样兼容单引号与未转义内嵌引号，保留完整 action 并丢弃残片。"""
    truncated = """```json
{
    'actions': [
        {
            'decision': 'speak',
            'reason': '第一条完整',
            'content': ["这里有"裸引号"也有[ponder]表情"]
        },
        {
            'decision': 'speak',
            'reason': '这一条输出到一半被 max_tokens 截断了..."""

    result = extract_json_from_text(truncated)
    assert isinstance(result, dict)
    assert result == {
        "actions": [
            {
                "decision": "speak",
                "reason": "第一条完整",
                "content": ['这里有"裸引号"也有[ponder]表情'],
            }
        ]
    }


def test_non_json_plain_text_returns_original() -> None:
    """完全不含 JSON 对象的普通文本应原样返回字符串。"""
    plain = "抱歉，我刚才走神了，没有按格式输出。"
    assert extract_json_from_text(plain) == plain


@pytest.mark.asyncio
async def test_chat_dispatch_and_str_content_compatibility() -> None:
    """验证 chat.py 分发层与群聊/私聊发送对单个 dict actions、content 为 str 的兼容。"""
    dispatcher = _DummyChatDispatcher()

    executed = await dispatcher._dispatch_response_texts(
        [
            '{"actions": {"decision": "speak", "reason": "单对象actions", "content": "单字符串"}}',
            '{"actions": ["脏字符串元素", {"decision": " silence ", "reason": "带空白decision"}]}',
        ],
        event=object(),
        uid="test-uid",
    )
    assert executed is True
    assert [kind for kind, _ in dispatcher.dispatched] == ["speak", "silence"]

    sent_lists: list[list[str]] = []

    class _SenderStub:
        async def send_group_text_list(self, *, text_list: list[str], **_kw: Any) -> None:
            sent_lists.append(text_list)

        async def send_private_text_list(self, *, text_list: list[str], **_kw: Any) -> None:
            sent_lists.append(text_list)

    stub_holder = type("H", (), {"message_sender": _SenderStub()})()
    await GroupChat.send_reply_message_separator(
        stub_holder, chat_text_list="群聊单条str", group_id=1, since_llm=10.0
    )
    await PrivateChat.send_reply_message_separator(
        stub_holder, chat_text_list="私聊单条str", user_id=2
    )
    assert sent_lists == [["群聊单条str"], ["私聊单条str"]]
