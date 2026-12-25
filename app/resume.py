"""简历仅在内存解析，不写入共享知识库。"""
from pathlib import Path


def read_resume(text="", filename="", data=b""):
    if len(data) > 5 * 1024 * 1024:
        raise ValueError("简历不能超过 5 MB")
    if filename:
        suffix = Path(filename).suffix.lower()
        if suffix not in {".pdf", ".docx", ".txt"} or not data:
            raise ValueError("请上传有效 PDF、DOCX、TXT 或直接输入文字")
        from app.knowledge import KnowledgeBase
        from app.core.errors import AppError
        try:
            pages = KnowledgeBase._parse(data, suffix)
        except AppError as exc:
            raise ValueError("无法读取简历，请使用可复制的文字") from exc
        text = "\n".join([*(p for _, p in pages), text])
    if not 0 < len(text.strip()) <= 30000:
        raise ValueError("请提供 1 至 30000 字简历或求职需求")
    return text.strip()
