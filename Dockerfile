FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

RUN install -d -m 0700 -o 10001 -g 10001 /app/data
COPY shop.py bot.py web.py run.py admin.css ./

USER 10001:10001
