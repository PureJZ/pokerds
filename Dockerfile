FROM python:3.11-slim
WORKDIR /app
COPY *.py *.html ./
ENV PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 poker
USER poker
CMD ["python3", "server.py", "gateway"]
