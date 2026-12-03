# 接班 v2 —— 运行镜像。
#
# 这是一个「没有语音模型」的部署形态：只跑纯 Python + SQLite，镜像约 60MB。
# 语音有两条路，都不适合塞进这个镜像：
#   - 本地识别：需要在宿主机装 ffmpeg + whisper.cpp 或 faster-whisper，
#     模型 200MB 起步（见 setup-voice.sh），属于载体不是代码；
#   - 云识别：把 ASR_BASE_URL / ASR_API_KEY 传进来即可，镜像不用动。
# 都没配时，服务照常启动，护理端自动退回键盘输入（前端会明说「语音未配置」）。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=8430 \
    JB_DB=/app/data/memory.db

WORKDIR /app

# 只拷运行时需要的东西；依赖是标准库，没有 requirements.txt 可装。
COPY server/  ./server/
COPY apps/    ./apps/
COPY shared/  ./shared/
COPY console/ ./console/

RUN useradd --create-home --uid 10001 jieban \
    && mkdir -p /app/data \
    && chown -R jieban:jieban /app
USER jieban

EXPOSE 8430

# slim 镜像没有 curl，用 Python 自己探活。
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import sys,urllib.request; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8430/api/health', timeout=2).status==200 else 1)"

CMD ["python3", "server/app.py"]
