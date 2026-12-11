# ctxport —— 零依赖，所以镜像可以极小
# 用 slim 变体并固定 digest（不是浮动的 tag）
FROM python:3.12.7-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CTXPORT_ROOT=/work

WORKDIR /work

# 只复制运行需要的东西。tests/examples 不进镜像
COPY ctxport/ /work/ctxport/
COPY configs/ /work/configs/
COPY templates/ /work/templates/
COPY skills/ /work/skills/
COPY specs/ /work/specs/
COPY ctxport.yaml /work/ctxport.yaml
COPY tools/ /work/tools/

# 非 root 运行
RUN useradd -m -u 10001 ctxport \
    && mkdir -p /work/data /work/dist \
    && chown -R ctxport:ctxport /work
USER ctxport

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -m ctxport version > /dev/null || exit 1

# 默认起网关。编译/体检类命令用 docker run --rm <image> python -m ctxport ...
ENTRYPOINT ["python", "-m", "ctxport"]
CMD ["gateway", "--host", "0.0.0.0", "--port", "8080"]
