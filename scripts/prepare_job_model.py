"""python -m scripts.prepare_job_model --model base [--offline]"""
import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from app.job_encoder import CACHE, MODELS, make_encoder


def measure(encoder):
    import numpy as np
    docs = ["C++ 服务端开发工程师 网络通信 Linux","财务审计与会计","前端开发工程师 React",
            "基于深度学习的图像识别与计算机视觉","人力资源招聘专员","MySQL 数据库管理员"]
    queries = ["C++ 后端网络编程","财务会计","React 网页开发","计算机视觉算法","人事招聘","数据库维护"]
    start = perf_counter()
    vectors = encoder.embed(docs)
    warm = perf_counter()
    q = encoder.embed(queries,query=True)
    ranks = (np.asarray(q) @ np.asarray(vectors).T).argmax(axis=1)
    hits = sum(int(i==j) for i,j in enumerate(ranks))
    return dict(model=encoder.spec.repo,revision=encoder.spec.revision,dim=len(q[0]),
                load_and_doc_ms=round(1000*(warm-start)),query_batch_ms=round(1000*(perf_counter()-warm)),
                top1_hits=hits,cases=len(queries))


def main():
    p = argparse.ArgumentParser(description="准备本地中文岗位检索模型，不改服务默认值")
    p.add_argument("--model",choices=MODELS,default="base")
    p.add_argument("--offline",action="store_true")
    args = p.parse_args()
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"]="1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"]="1"
    encoder = make_encoder(args.model)
    spec = encoder.spec
    if not args.offline:
        from huggingface_hub import snapshot_download
        try:
            folder = Path(snapshot_download(spec.repo,revision=spec.revision,cache_dir=CACHE,
                token=False,endpoint="https://huggingface.co",max_workers=2,
                allow_patterns=["*.json","vocab.txt","sentencepiece.bpe.model","1_Pooling/config.json",
                                "model.safetensors" if args.model=="small" else "pytorch_model.bin"],
                ignore_patterns=["onnx/*"],etag_timeout=12))
        except (OSError,RuntimeError,ValueError) as error:
            p.error(f"下载失败 {type(error).__name__}，请检查 Hugging Face 网络；原模型配置未改变。")
        # 本次检查只读刚下载的快照，不能让半成品成为业务模型。
        encoder.model_name = str(folder)
        encoder.revision = None
    result = measure(encoder)
    print(json.dumps(result,ensure_ascii=False))
    if result["top1_hits"] < 4:
        p.error("中文检索样例未通过，未标记为可用")
    if not args.offline:
        (folder/".validated").touch()


if __name__ == "__main__":
    main()
