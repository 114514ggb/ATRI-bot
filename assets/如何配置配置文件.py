
#先把文件config copy.json,supplier_config copy.json重命名成config.json,supplier_config.json再根据注释填写
{
    "platforms": {
        # connection_type 决定用哪个配置, 四种模式: WebSocket_client / WebSocket_server / http / qqbot
        #WebSocket_client
        "napcat": {
            "adapter": "onebot",
            "connection_type": "WebSocket_client",
            "access_token": "ATRI114514",
            "url": "127.0.0.1:8888",       # 连接地址
            "enabled": True,               # 可选,默认 True
            "source_name": ""              # 可选,空=取平台名
        },
        "luckylillia": {
            "adapter": "luckylillia",
            "connection_type": "WebSocket_client",
            "access_token": "",
            "url": "127.0.0.1:8094",
            "enabled": False,
            "source_name": ""
        },

        
        #WebSocket_server
        "napcat_server": {
            "adapter": "onebot",
            "connection_type": "WebSocket_server",
            "access_token": "ATRI114514",
            "host": "0.0.0.0",           # 监听地址
            "port": 8888,                # 监听端口
            "enabled": False,
            "source_name": ""
        },
        #http
        "napcat_http": {
            "adapter": "onebot",
            "connection_type": "http",
            "access_token": "ATRI114514",
            "url": "http://127.0.0.1:8888",
            "host": "127.0.0.1",
            "port": 8888,
            "enabled": False,
            "source_name": ""
        },
        #qqbot (QQ 官方机器人,不要使用,还在开发中，绝大多数功能什么的不太能正常使用
        "qqbot": {
            "adapter": "qqbot",
            "connection_type": "qqbot",
            "app_id": "",                  # QQ 开放平台机器人 AppID
            "app_secret": "",              # QQ 开放平台机器人 AppSecret(敏感,不要提交到仓库)
            "sandbox": False,              # 可选,True=沙箱环境 sandbox.api.sgroup.qq.com
            "text_chunk_size": 1500,       # 可选,单条文本最大字符数,超出自动分片
            "max_passive_replies": 5,      # 可选,同一条入站消息最多被动回复次数(官方上限 5)
            "allow_proactive": False,      # 可选,无被动回复目标时是否发送主动消息(受官方配额限制)
            # "id_map": {"group": {"<group_openid>": 123456789}, "user": {"<user_openid>": 10001}},  # 可选,openid→整数ID手工映射
            "enabled": False,
            "source_name": ""
        }
    },
    "network": { #全局 HTTP 出口的 DNS 与代理，整段可以不写（默认系统 DNS）
        "dns_mode": "system", #system=系统 DNS(getaddrinfo,兼容性最好) / custom=用 dns_nameservers 指定的 DNS / cares=沿用 aiohttp 默认(装了 aiodns 时即 c-ares)
        "dns_nameservers": [], #dns_mode=custom 时必填,如 ["223.5.5.5", "119.29.29.29"]
        "proxy": "", #HTTP(S) 代理地址,如 http://127.0.0.1:7890；留空表示直连
        "proxy_bypass": [ #不走代理的主机(完全相等或域名后缀匹配)
            "bots.qq.com",
            "api.sgroup.qq.com",
            "sandbox.api.sgroup.qq.com",
            "localhost",
            "127.0.0.1",
            "::1"
        ],
        "trust_env": False, #是否读取环境变量里的代理配置(HTTP_PROXY 等)
        "connect_timeout": 10, #建连超时(秒)
        "total_timeout": 30, #单次请求整体超时(秒)
        "probe_hosts": [ #启动时 DNS 自检探测的主机
            "bots.qq.com",
            "api.sgroup.qq.com"
        ]
    },
    "root_user_id": 2631018780,#root用户的qq号，有执行命令的最高权限，不管在哪个群都会无视其他配置名单强制接受这个qq号的消息
    "file_path":{#没事的话可以不配置目录,使用默认的即可,注意如果没有对应目录的话会自动创建
        "resolve_paths": False,#是否强制将相对路径转为绝对路径
        "create_dirs": False,#是否目录创建,确保目录存在
        "document_root": None,#项目的资源根目录，如表情包、音频等目录的配置位置,如果为空就是默认在根目录下的/document文件夹下,有需要的人可以换个位置但是不建议
        "emoji": None,#表情目录的绝对路径,为空的话默认是 项目的根目录/document/img/emojis
        "relative_to_root":{#根目录在main.py脚本的位置会自动获取
            "commands":"atribot/commands", #加载提供系统使用命令的目录
            "chat_manager":"atribot/LLMchat/character_setting", #角色设定所在的目录
            "supplier_config_path":"assets/supplier_config.json", #供应商配置文件路径
            "tool_calls":"atribot/LLMchat/tools",#供ai调用工具实现文件夹
            "mcp_config":"atribot/LLMchat/MCP/mcp_server.json", #MCP 配置文件路径
            "agent_skills":"atribot/LLMchat/skills/agent_skills", #读取skills的目录
            "plugins":"atribot/plugins" #插件目录
        },
        "relative_to_document":{#相对于 document_root 的目录
            "audio":"audio", #音频目录
            "file":"file", #文件目录
            "img":"img", #图片目录
            "video":"video", #视频目录
            "temp":"temp", #临时目录
            "work":"work" #沙盒本地工作区(none/non_sandbox/local 后端默认使用,可以不写由程序补默认值)
        },
        "path_mapping": {
            "c:/程序文件/python/ATRI-main": "/mnt/c/程序文件/python/ATRI-main" #路径前缀的映射，bot 和协议端不在同一文件系统时用于转换发送的 `file://` 路径。为空时不做任何转换
        }
    },
    "model":{ 
        "connect":
        {
            "supplier":"zaxprisのapi",#配置的聊天模型来自的供应商(对应 supplier_config.json 中 api[].name)
            "model_name":"Nvidia/deepseek-ai/deepseek-v4-flash",#配置的聊天模型名称(对应 supplier_config.json 中 models 的 key)
            "user_global_context":True #上下文模式: True=群聊每个人独立上下文（使用自己的私聊上下文）, False=每个群的人共享一个群聊上下文
        },
        "group_chat":{#群聊专用模型(可选)。supplier/model_name 留空、写成 {} 或整段删掉,都回退上面的 connect 主模型;WebUI 保存后立即生效
            "supplier":"",#对应 supplier_config.json 中 api[].name
            "model_name":""#对应 supplier_config.json 中 models 的 key
        },
        "private_chat":{#私聊专用模型(可选),回退规则同上
            "supplier":"",
            "model_name":""
        },
        "chat_parameter":{#聊天模型会使用的参数配置
            "thinking_level":"high",#minimal,low,medium,high
            "temperature":0.3,
            "max_tokens": 8000,
            "response_format":{ "type": "json_object" },#我还挺支持用这个参数的这样效果还行一般不会出现无法解析的格式
            "stream":False,
            "tool_choice": "auto"
        },
        "tavily_search_API_key":"",#一个网络搜索的api挺好用的(免费) https://docs.tavily.com/
        "detection_image":{#用于视觉辅助,给没有视觉的模型提供文字描述使用的模型
            "supplier":"bigModel",
            "model_name":"GLM-4.6V-Flash"
        },
        "detection_audio":{#给没有输入音频能力的模型提供文字描述使用的模型
            "supplier":"",
            "model_name":""
        },
        "detection_video":{#给没有输入视频能力的模型提供文字描述使用的模型
            "supplier":"bigModel",
            "model_name":"GLM-4.6V-Flash"
        },
        "memory":{#总结群聊天内容做为模型记忆的模型
            "summarize_model":{
                "supplier":"zaxprisのapi",
                "model_name":"Nvidia/moonshotai/kimi-k2-instruct-0905"
            }
        },
        "agency_Agent":{#给ai子代理使用的模型
            "supplier":"zaxprisのapi",
            "model_name":"Nvidia/moonshotai/kimi-k2.6"
        },
        "standby_model":[#当主聊天模型尝试失败后会使用的其他供应商或其他的模型,但是备用模型会使用的model参数是一个默认的通用参数硬编码在里面
            {            
                "supplier":"星见雅api",
                "model_name":"z-ai/glm-5.1"
            },            
            {
                "supplier":"zaxprisのapi",
                "model_name":"Nvidia/deepseek-ai/deepseek-v4-pro"
            },
            {
                "supplier":"zaxprisのapi",
                "model_name":"Nvidia/moonshotai/kimi-k2-instruct"
            },
            {
                "supplier":"zaxprisのapi",
                "model_name":"Nvidia/moonshotai/kimi-k2-instruct-0905"
            },
            {
                "supplier":"deepseek",
                "model_name":"deepseek/DeepSeek-V4-Flash"
            },
            {
                "supplier":"bigModel",
                "model_name":"GLM-4.6V-Flash"
            }
        ],
        "RAG":{#对模型提供记忆搜索支持的嵌入式模型
            "enable":True,#这个目前没什么用修不修改不影响,整个项目需要依赖这个
            "dimensions":1024,#这是嵌入模型的向量维度
            "use_embedding_model":{#一般配置这个就行了
                "supplier":"ollama_embed",
                "model_name":"dengcao/Qwen3-Embedding-0.6B:F16"
            },
            "use_reranker_model":{#下面的配置目前没用
                "supplier":"ollama_embed",
                "model_name":"dengcao/Qwen3-Reranker-8B:Q4_K_M"
            },
            "vector_database":{

            }
        }
    },
    "ai_chat":{
        "playRole":"ATRI_simplify",#聊天采用的人设名要是前面chat_manager里面有的人物，不然就是没有人设
        "ai_max_record":10,#上下文的消息存储的消息轮数(-1表示不限制条数,仅按Token预算触发压缩)
        "group_max_record":20,#群消息缓存的消息条数量为ai上下文的
        "private_max_record":20,#user上下文消息轮数限制(-1表示不限制条数)
        "max_context_tokens":262144,#双段拼接总上下文Token保守预算上限(默认256k=262144),每次请求前超预算自动压缩
        "max_output_tokens":32768,#单次输出预留的最大Token长度(默认32k=32768)
        #历史多模态上限:WebUI 保存后由回调热更新,无需重启
        "history_image_limit":2,#历史上下文最多保留几张真实图片给多模态模型;0=全部转文字描述,-1=不限制;不写默认2
        "history_audio_limit":1,#历史上下文最多保留几段真实音频;0=全部转文字描述,-1=不限制;不写默认1
        "history_video_limit":1#历史上下文最多保留几段真实视频;0=全部转文字描述,-1=不限制;不写默认1
    },#注意消息轮数是指你输入一条消息然后等到ai回复一次这就是一轮,这一轮里面可能包含ai多次工具调用什么的
    "sand_box":{#沙盒环境配置：由顶层 type 直接指定当前全局使用的后端，各后端独立配置保存在各自子块中，切换 type 时互不覆盖
        #type 当前全局使用的沙盒后端类型(可通过 /env use <type> 或 Web 管理面板热切换)：
        #  "docker" (默认) Docker容器隔离沙盒，详细参数配置在下方 "docker" 子块(见 atribot\LLMchat\sandbox\docker_sandbox.py)
        #  "local"  (兼容旧写法 "none") 本机直执行(无隔离，注意安全)，支持Linux/Windows，详细参数配置在下方 "local" 子块(见 atribot\LLMchat\sandbox\no_sandbox.py)
        #  "e2b"    E2B云端沙盒，详细参数配置在下方 "e2b" 子块(见 atribot\LLMchat\sandbox\E2B_sandbox.py)
        "type":"docker",
        "idle_ttl_seconds":1800,#容器/云沙盒闲置且无后台任务时的自动休眠秒数(0表示不自动休眠，下次调用自动唤醒)
        "local":{#本机直执行后端配置
            "work_dir":"",#本地工作区根目录，留空默认使用 document/work
            "shell":""#指定shell程序(如 powershell/cmd/bash)，留空自动探测(Linux用/bin/sh; Windows优先找Git Bash,找不到退回cmd)
        },
        "docker":{#Docker容器后端配置
            "image":"atri-sandbox:latest",#启动的容器镜像名称
            "work_dir":"/workspace",#容器内工作区根目录
            "mem_limit":"1024m",#容器内存上限
            "network_mode":"bridge"#容器网络模式(如无网隔离可填 "none")
        },
        "e2b":{#E2B云端沙盒后端配置
            "template":"code-interpreter-v1",#E2B云端环境模板
            "api_key":""#E2B API密钥(留空时自动读取环境变量 E2B_API_KEY)
        },
        #tool_prompts 给沙盒相关工具(run_python_code / run_command / check_command / kill_command / send_file / add_file / read_multimodal_content)追加或替换描述：
        #  值写字符串 → 追加到内置环境描述之后；写 {"description":"...","append":"..."} → 整体替换 / 追加
        #  例如 {"run_command": "本项目额外使用了 uv 管理依赖，python 请用 uv run python"}
        "tool_prompts":{},
        #tools 显式启停沙盒工具(默认全部启用)：例如 {"send_file": False} 表示不把 send_file 暴露给模型
        "tools":{},
        #shell_jobs 通用终端命令与后台任务控制参数(均可省略走默认值)：
        "shell_jobs":{
            "default_timeout_ms":120000,#run_command前台默认等待毫秒数(超时不杀进程，自动转后台并返回shell_id)
            "max_timeout_ms":600000,#前台等待上限毫秒数
            "max_concurrent_jobs":10,#同时运行的后台命令数量上限
            "max_tail_chars":4000,#单任务内存尾部输出缓冲上限(字符)，完整日志写入 document/temp/shell_logs
            "log_retention_count":50,#保留的近期已结束后台任务记录数上限
            "notify_debounce_ms":500#同会话后台任务完成自动通知(trigger_internal_thought)的防抖合并窗口(毫秒)
        }
    },
    "tool_presets": {#各个聊天模块所使用的工具列表, 列表元素可写单个工具名, 或写 {"mcp": ["fetch"]} 按 mcp_server.json 中的服务名整批启动并引入该服务下的所有工具
        # group_chat / private_chat / agency_Agent 三个模块都支持三种取值:
        # 1) 列表(白名单): 只有列表内的工具(含 {"mcp": [...]} 展开的 MCP 工具)会直接暴露给模型; 列表为空代表该模块没有任何工具
        # 2) 字典: {"default": [...], "deferred": [...]} 拆分为"默认启用"与"待发现"两组 (如 group_chat)
        # 3) null: 不限制, 该模块直接使用全部已加载的工具 (不推荐, 很多工具是专有的)
        # 注意: 省略某个模块的键 != null, 省略后该模块等于没有工具(日志有警告), 想用全部工具必须显式写 null
        # {"mcp": ["服务名"]}: 可放在单列表/default/deferred 中, 即使 mcp_server.json 里该服务 active 为 false 也会自动启动并加载其下的一批工具
        "group_chat": {#群聊使用的工具
            "default": [#默认直接暴露, 模型可直接调用
                "web_search", "web_extract",
                "memory_search", "memory_storage",
                "load_skill_prompt", "get_user_info",
                "tool_search",#用于发现并临时启用 deferred 中的工具,如果配置了deferred必须要配置这个工具不然发现不了
                {"mcp": []}#填写 mcp_server.json 中的服务名(如 "fetch")即可启动并整批加入该 MCP 下的全部工具
            ],
            "deferred": [#待发现工具, 不会直接暴露; 模型可通过 tool_search 搜索后在本轮临时启用(仅本轮有效)
                # 注意: tool_search 与 deferred 必须成对出现(WebUI保存时会校验):
                #   配了 deferred 就必须把 tool_search 加进 default, 不然发现不了
                #   default 里有 tool_search 就必须在 deferred 至少放一个工具, 不然没有可发现的内容
                "run_python_code",
                "run_command", "check_command", "kill_command",
                "send_file","add_file",
                "send_image_message",
                "memory_update",
                "schedule_self_trigger", "sub_agent"
            ]
        },
        "private_chat": {#私聊使用的工具, 也可以写成普通列表(白名单)
            "default": [
                "web_search", "memory_search",
                "load_skill_prompt", "get_user_info",
                "tool_search"
            ],
            "deferred": [
                "run_python_code",
                "run_command", "check_command", "kill_command",
                "send_file","add_file",
                "send_image_message","send_speech_message",
                "memory_update",
                "schedule_self_trigger"
            ]
        },
        "agency_Agent": [#子代理(子 agent)使用的工具, 不支持 tool_search 发现机制, 字典格式时只取 default 部分
            "load_skill_prompt",
            "run_command", "check_command", "kill_command",
            "send_file","add_file",
            "get_user_info", "memory_search",
            "web_search", "web_extract"
        ]
        # 如需某个模块使用全部工具: "模块名": null
        #但是不推荐这么做,很多工具都是专有的
    },
    "group_white_list":[
        2169027872#有效的群白名单
    ],
    "group_initiative_chat_white_list":[#默认的启动主动聊天的名单，首先这个名单出现过的要也在group_white_list出现过，才有效
    ],
    "group_information_extraction":[#默认的启动群消息提取，会由summarize_model配置的模型进行提取然后存入数据库
    ],
    "private_chat_white_list":[#启动私聊的列表
    ],
    "initiative_chat_keyword_trigger":[#主动聊天的关键词触发列表，群里出现这些词（子串匹配、大小写不敏感）时更倾向主动接话
        "哈基莉","atri-bot"#不写这一项时使用内置默认(哈基莉/atri-bot/ATRI-bot)；写成空数组[]则关闭关键词触发
    ],
    "database":
    {
        "host":"127.0.0.1",#数据库连接ip地址
        "port":5432,#连接的端口号
        "user":"postgres",#连接数据库的user名称
        "password":"180710",#密码
        "database":"atri"#连接的数据库名（可用环境变量 ATRI_DB_NAME 覆盖）
    },
    "web_panel":{#Web 管理面板的配置，可选；整个节点不写的话默认启用、监听 127.0.0.1:5125
        "enable":True,#是否启动管理面板，启动后浏览器访问 http://127.0.0.1:端口/admin/
        "host":"127.0.0.1",#面板监听的地址，默认只绑本机；容器部署要写 0.0.0.0 才能从宿主机访问(可用环境变量 ATRI_WEB_PANEL_HOST 覆盖)
        "port":5125,#面板监听的端口，默认 5125(可用环境变量 ATRI_WEB_PANEL_PORT 覆盖)
        "access_token":"ATRI",#面板主令牌(登录口令)，建议32字符以上随机值；留空读环境变量 ATRI_PANEL_TOKEN，两者都没有时面板接口全部返回503，登录页用口令换取会话令牌（默认 4 小时有效）
        "session_ttl_hours":4,#登录会话的固定有效期（小时，1-24），默认 4；到期后 WebUI 自动退出登录
        "mask_secrets":True,#配置接口是否对密钥打码(默认 True)：开启后 access_token/database.password/平台 token/供应商 api_key/MCP env 在面板里只显示 __KEEP__，保存时自动还原为旧值；设为 False 会回吐真实密钥(不建议)
        "block_weak_token":False,#是否硬性拒绝弱主令牌登录(默认 False)：开启后主令牌短于 16 字符或与平台 access_token 相同，登录接口直接 403
        "db_console_readonly":False#SQL 控制台是否只读(默认 False)：开启后只允许 select/show/explain 等查询语句，写语句返回 403
    },
    "tts":{#语音合成(TTS,可选，需自备 GPT-SoVITS 服务)，不配则使用内置默认情感与 document/audio/tts_reference 下的参考音频
        "api_url":"http://127.0.0.1:9880",#GPT-SoVITS 接口地址
        "emotions":{#情感名 -> 参考音频；相对路径相对于该项目配置文件所在目录解析，跨平台建议直接写绝对路径
            "平静":{#情感名（可自定义，命令/工具的 --emotion 取值即来源于此）
                "refer_wav_path":"D:/tts_reference/夏生さんが望むのでしたら.mp3",#参考音频的完整路径（Windows 请用正斜杠或双反斜杠）
                "prompt_text":"夏生さんが望むのでしたら",#参考音频的对应文本
                "prompt_language":"ja"#参考文本对应的语言
            }
        }
    }
}


#下面就是对supplier_config.json配置的注释
{
    "api":[
        {
            "name":"deepseek",#作为上面supplier参考的名称
            "base_url":"https://api.deepseek.com/chat/completions",#只接受有openai兼容的地址
            #一般要在地址后面加上 v1/chat/completions
            #比如谷歌的openai兼容地址https://generativelanguage.googleapis.com/v1beta/openai
            #要加后才能用https://generativelanguage.googleapis.com/v1beta/openai/v1/chat/completions
            #对于嵌入模型就一般不需要了比如这个https://api.siliconflow.cn/v1/embeddings
            #如果有的api文档里有写的话使用curl里面的url地址
            "api_key":"sk-????",#你的密匙这个可以是一个list类型，那样的话就可以输入多个密匙成为一个号池
            "extra_body": {
                "user_id": "{{user_id}}"
            },#可选，自定义聊天请求体字段，同样支持{{session_uuid}}或{{user_id}}占位符及嵌套JSON对象，仅注入聊天补全请求
            #这个参数在ds的情况下会增加缓存命中
            "models":{
                "deepseek-chat": {#模型名称(对应上面使用的"model_name")和对应的模型参数
                    #可以输入的多模态类型
                    "visual_sense": False,  #是否支持输入视觉/图像
                    "audio_sense": False,   #是否支持输入音频/语音
                    "video_sense": False,   #是否支持输入视频
                    "document_sense": False  #是否支持输入复杂文档(如PDF解析)
                },
                "deepseek-reasoner": {#可以不写代表默认都不支持
                }
            }
        },
        {
            "name":"opencodeのgo",
            "base_url":"https://opencode.ai/inference/go/openai/v1/chat/completions",
            "api_key":"oc_sk_114514",
            "headers": {
                "x-opencode-session": "{{session_uuid}}"
            },#请求头自定义，也可以插入{{session_uuid}}或{{user_id}}来替换成每个会话的id标识
            "models":{
                "glm-5.3-flash": {
                    "visual_sense": True
                },
                "deepseek-v4.1-flash": {
                    "visual_sense": True
                },
                "subq-savant-1.4-free": {
                    "visual_sense": True
                },
                "beam-contributor": {}
            }
        },
        {
            "name":"bigModel",
            "base_url":"https://open.bigmodel.cn/api/paas/v4/chat/completions",
            "api_key":"???",#https://open.bigmodel.cn/ (免费)质谱模型的api_key用于视觉辅助没有的视觉的模型提供文字描述
            "models":{
                "GLM-4.7-Flash": {
                    "visual_sense": False
                },
                "GLM-4.6V-Flash": {
                    "visual_sense": True
                },
                "GLM-4-Flash-250414": {
                    "visual_sense": True
                },
                "GLM-4.1V-Thinking-Flash": {
                    "visual_sense": True
                }
            }
        },
        {
            "name":"google",
            "base_url":"https:???",
            "api_key":[
                "AIzaSyDsd4zsgSzI33nfv7DKy1uo-bHpJEaYAP0",#像这样可以配置一个号池，请求时会按照顺序轮流使用里面的key
                "AIzaSyAIlKkjK_nTDQfP84jIDqBmf51mF3e1gws",
                "AIzaSyDdWvgr38Kl28UqmdPfD_8KapB4KHtdEwA",
                "AIzaSyCF9hJhH3dn9Q_-SSjorkJPlsSB0Y6dzMw",
                "AIzaSyCczwFSbyNt8tSyzN1suCgzl9l7urIjT9k",
                "AIzaSyCLbAR5drM-VRzrTFErA0XWrmlPHXFnHY4",
                "AIzaSyDWgpOO2eSv7Jwo_9S-ifeP6Xi23hVIqS8",
                "AIzaSyBdStUPjfcAODSiI1wHCMW-6P_sLS52p5o",
                "AIzaSyAjJZTWz5QGbGEkIXmsJR_gHR89iBjMbDw",
                "AIzaSyDxIEbCfbpr5k6D-4jMklOCU06IkWXPL08"
            ],
            "models":{
                "gemini-2.5-flash": {
                    "visual_sense": True
                },
                "gemini-2.5-pro": {
                    "visual_sense": True
                },
                "gemini-3-flash-preview": {
                    "visual_sense": True
                },
                "gemini-2.5-flash-image-preview": {
                    "visual_sense": True
                }
            }
        },
    ]
}
