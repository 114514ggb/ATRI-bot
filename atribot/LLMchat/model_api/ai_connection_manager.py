import json
from dataclasses import dataclass, field
from typing import Any, Dict

from atribot.core.atri_config import atriConfig
from atribot.core.service_container import ServiceBase
from atribot.LLMchat.model_api.llm_api_account_pool import ai_api_account_pool
from atribot.LLMchat.model_api.model_api_basics import model_api_basics
from atribot.LLMchat.model_api.universal_async_llm_api import universal_ai_api


@dataclass(slots=True)
class ai_api_connection:
    """
    用于描述对一个供应商的连接
    """
    name:str
    """连接供应商的名称"""
    
    base_url:str = ""
    """供应商api地址"""
    
    api_key:str = ""
    """验证token"""
    
    model_dict: Dict[str, Dict[str, str | bool]] = field(default_factory=dict)
    """支持的模型信息，格式: {model_name: {parameter: value}}"""
    
    model_parameter: Dict[str, any] = field(default_factory=dict)
    """模型默认参数"""

    headers: Dict[str, Any] = field(default_factory=dict)
    """自定义请求头（占位符 {{session_uuid}} / {{user_id}} 每次请求解析）"""

    extra_body: Dict[str, Any] = field(default_factory=dict)
    """自定义聊天请求体字段（占位符 {{session_uuid}} / {{user_id}} 每次请求解析）"""
    
    connection_object: model_api_basics|None = field(default=None)
    """用于连接的实例（延迟初始化）"""
    

    def __post_init__(self):
        if self.connection_object is None:
            if self.base_url and self.api_key:
                self.connection_object = universal_ai_api(
                    base_url=self.base_url,
                    api_key=self.api_key,
                    extra_headers=self.headers,
                    extra_body=self.extra_body,
                )
            else:
                raise ValueError("初始化供应商api缺少初始化的值!")
        else:
            if self.headers and hasattr(self.connection_object, "extra_headers"):
                self.connection_object.extra_headers = self.headers
            if self.extra_body and hasattr(self.connection_object, "extra_body"):
                self.connection_object.extra_body = self.extra_body
        if self.model_parameter is not None:
            self.connection_object.update_parameters(self.model_parameter)
    
class LLMConnectionManager(ServiceBase):
    """ai供应商的api连接管理类"""
    
    def __init__(self):
        self.connections:Dict[str,ai_api_connection] = {}
        """管理维护的供应商字典"""

    @classmethod
    async def factory(cls, config: atriConfig) -> "LLMConnectionManager":
        instance = cls()
        await instance.initialize_connections(config.file_path.supplier_config_path)
        return instance

    async def cleanup(self) -> None:
        await self.close()

    async def initialize_connections(self, path: str) -> None:
        """读取文件然后初始化连接

        Args:
            path (str): 参数文件路径
        """
        print("初始化供应商连接")
        try:
            with open(path, 'r', encoding='utf-8') as f:
                config_data:dict = json.load(f)
            
            for api_config in config_data.get("api", []):
                api_config:dict
                try:
                    api_key = api_config["api_key"]
                    raw_headers = api_config.get("headers")
                    extra_headers: Dict[str, Any] = (
                        {
                            key: value
                            for key, value in raw_headers.items()
                            if isinstance(key, str) and key.strip() and value is not None and value != ""
                        }
                        if isinstance(raw_headers, dict)
                        else {}
                    )
                    raw_extra_body = api_config.get("extra_body")
                    extra_body: Dict[str, Any] = (
                        {
                            key: value
                            for key, value in raw_extra_body.items()
                            if isinstance(key, str) and key.strip() and value is not None and value != ""
                        }
                        if isinstance(raw_extra_body, dict)
                        else {}
                    )
                    
                    if isinstance(api_key,list):
                        #list就使用号池
                        connection_object = await ai_api_account_pool(
                            base_url=api_config["base_url"],
                            api_key_pool=api_key,
                            extra_headers=extra_headers,
                            extra_body=extra_body,
                        ).initialize()
                    else:
                        connection_object = await universal_ai_api.create(
                            base_url=api_config["base_url"],
                            api_key=api_key,
                            extra_headers=extra_headers,
                            extra_body=extra_body,
                        )

                    connection = ai_api_connection(
                        name=api_config["name"],
                        model_dict=api_config.get("models", {}),
                        model_parameter=api_config.get("model_parameter", {}),
                        headers=extra_headers,
                        extra_body=extra_body,
                        connection_object = connection_object
                    )
                    
                    self.connections[api_config["name"]] = connection
                                        
                except (ValueError, TypeError) as e:
                    print(f"初始化 {api_config.get('name', '未知API')} 连接失败: {e}")
                    
            print("供应商连接已完成！\n")
                
        except (FileNotFoundError, json.JSONDecodeError, KeyError) as e:
            print(f"初始化连接失败: {e}")
        

    def add_connection(self, **config) -> None:
        """添加一个供应商连接

        Args:
            config: 初始化ai_api_connection需要参数,必须要有name和connection_object
        """
        try:
            connection = ai_api_connection(
                name=config["name"],
                base_url=config.get("base_url", ""),
                api_key=config.get("api_key", ""),
                model_dict=config.get("model_dict", {}),
                headers=config.get("headers", {}),
                extra_body=config.get("extra_body", {}),
                connection_object=config["connection_object"],
                model_parameter=config.get("model_parameter", None)
            )
            
            self.connections[config["name"]] = connection
            
        except KeyError as e:
            print(f"添加供应商失败: 缺少必要参数 {e}")

    def get_model_information(self, manager_name:str, model_name:str)->dict:
        """返回对应模型的信息

        Args:
            manager_name (str): api供应商名称
            model_name (str): 模型名称

        Returns:
            dict: 参数字典
        """
        return self.connections[manager_name].model_dict[model_name]
    
    async def del_connection(self, name: str) -> bool:
        """删除一个供应商连接

        Args:
            name (str): 供应商名称

        Returns:
            bool: 是否成功删除
        """
        if name in self.connections:
            await self.connections[name].connection_object.close()
            del self.connections[name]
            return True
        return False
    
    async def close(self):
        """关闭所有连接"""
        for _, conn in self.connections.items():
            conn:ai_api_connection
            await conn.connection_object.close()
            
    def get_filtration_connection(
        self,
        supplier_name: str = "",
        model_name: str = ""
    ) -> list[ai_api_connection]:
        """返回筛选的供应商,可根据model_name或supplier_name来筛选

        Args:
            supplier_name (str, optional): 供应商的名称. Defaults to "".
            model_name (str, optional): 模型的名称. Defaults to "".

        Returns:
            list[universal_ai_api]: 返回包含供应商连接的list，没有返回空list
        """
        if supplier_name:
            return [self.connections[supplier_name]]
        
        result = []
        
        for name, conn in self.connections.items():
            conn:ai_api_connection
            if supplier_name and name != supplier_name:
                continue
                
            if model_name:
                if not any(model == model_name for model in conn.model_dict):
                    continue
                    
            if conn.connection_object:
                result.append(conn.connection_object)
                
        return result
