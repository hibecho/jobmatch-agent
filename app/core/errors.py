# 统一业务异常：AppError 表达文件、索引或模型服务中的可预期错误。
# status_code 是 HTTP 状态码，code 是错误码，message 是用户可读提示。
# main.py 捕获业务异常并生成带 request_id 的响应，错误与正常拒答分别处理。

class AppError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
