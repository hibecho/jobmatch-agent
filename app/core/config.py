# 集中配置入口：Pydantic Settings 负责读取参数并校验类型和取值范围。
# 常规优先级：构造时显式参数、进程环境变量、根目录 .env、代码默认值。
# 默认切分 500 字符、重叠 50 字符，要求 0 <= overlap < chunk_size。
# 默认 top_k=5、证据正文预算 6000 字符，数据目录为 storage。
# 仅使用本地语义模型向量化，默认仅从本地缓存加载模型。
# 密钥从配置读取，不应写进源码或日志；修改配置后需重启服务。
# 改变向量或切分参数需建立对应索引；评估脚本可显式覆盖这些默认值。

from pathlib import Path
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / '.env', env_file_encoding='utf-8', extra='ignore')
    data_dir: Path = ROOT / 'storage'
    chunk_size: int = Field(default=500, ge=20, le=10000)
    #同一页内相邻片段的重叠长度
    overlap: int = Field(default=50, ge=0)
    embedding_model_name: str = 'BAAI/bge-small-zh-v1.5'
    embedding_revision: str = '7999e1d3359715c523056ef9478215996d62a620'
    embedding_local_files_only: bool = True
    #默认检索最多 5 个候选片段，请求可覆盖
    top_k: int = Field(default=5, ge=1, le=20)
    #筛选后证据正文的总长度预算
    context_budget: int = Field(default=6000, ge=100, le=30000)
    semantic_min_similarity: float = Field(default=0.5, ge=0, le=1)
    semantic_rescue_min_similarity: float = Field(default=0.4, ge=0, le=1)
    semantic_rescue_min_lexical_coverage: float = Field(default=0.75, ge=0.5, le=1)
    deepseek_api_key: str = ''
    deepseek_base_url: str = 'https://api.deepseek.com'
    deepseek_model: str = ''
    llm_timeout: float = Field(default=60, gt=0, le=300)
    llm_max_tokens: int = Field(default=1500, ge=100, le=8000)

    @model_validator(mode='after')
    def validate_overlap(self):
        if self.overlap >= self.chunk_size:
            raise ValueError('overlap 必须小于 chunk_size（单位均为字符）')
        return self
