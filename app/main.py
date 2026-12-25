# 后端 HTTP 接口入口，负责将网页请求交给知识库与问答服务。
# 提供文档列表、索引构建、问答与健康状态接口。
# create_app 创建配置、KnowledgeBase 和 RAGService；统一异常响应并分配 request_id。
# 文档由管理员离线导入，HTTP 不提供文件接收接口。

"""Minimal knowledge-base HTTP API."""

import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.config import Settings
from app.core.errors import AppError
from app.knowledge import KnowledgeBase
from app.rag import RAGService
from app.schemas import AskRequest, AskResponse, DocumentList, IndexRequest, IndexStatus


def create_app(settings=None):
    settings = settings or Settings()
    application = FastAPI(title='企业知识库问答系统', version='0.2.0')
    knowledge = KnowledgeBase(settings)
    application.state.knowledge = knowledge
    application.state.rag = RAGService(settings, knowledge)

    @application.middleware('http')
    async def request_id(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex
        response = await call_next(request)
        response.headers['X-Request-ID'] = request.state.request_id
        return response

    def error_response(request, status_code, code, message):
        return JSONResponse(status_code=status_code, content={
            'path': 'error', 'code': code, 'message': message,
            'request_id': getattr(request.state, 'request_id', uuid.uuid4().hex),
        })

    @application.exception_handler(AppError)
    async def controlled_error(request, exc):
        return error_response(request, exc.status_code, exc.code, exc.message)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return error_response(request, 422, 'validation_error', '请求参数不合法，请检查问题、Top-K 或索引模式。')

    @application.exception_handler(Exception)
    async def unexpected_error(request, exc):
        return error_response(request, 500, 'internal_error', '服务处理失败，请查看服务日志。')

    @application.get('/health')
    def health():
        status = knowledge.status()
        documents = knowledge.list_documents()
        return {'status': 'ok', 'index_ready': status.chunk_count > 0, 'index': status.model_dump(),
                'answer_mode': 'deepseek' if settings.deepseek_api_key else 'extractive_fallback',
                'model': settings.deepseek_model if settings.deepseek_api_key else None,
                'index_pending': sum(not doc['indexed'] for doc in documents)}

    @application.get('/documents', response_model=DocumentList)
    def documents():
        items = knowledge.list_documents()
        return DocumentList(documents=items, total=len(items))

    @application.post('/index', response_model=IndexStatus)
    def index(request: IndexRequest):
        return knowledge.build(request.mode)

    @application.post('/ask', response_model=AskResponse)
    def ask(body: AskRequest, request: Request):
        return application.state.rag.answer(body, request.state.request_id)

    return application


app = create_app()
