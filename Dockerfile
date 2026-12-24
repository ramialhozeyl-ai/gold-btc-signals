FROM python:3.12-slim
RUN pip install --no-cache-dir tzdata
WORKDIR /app
COPY bot.py .
CMD ["python", "-u", "bot.py", "forever"]
