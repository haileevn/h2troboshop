FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

RUN install -d -m 0700 -o 10001 -g 10001 /app/data
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY bank_payments.py shop.py bot.py web.py run.py partner.py partner_views.py admin.css partner.css partner-login.js ./

USER 10001:10001
