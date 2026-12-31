FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt daikin2mqtt_status.py daikin2mqtt_cmd.py ./
RUN pip install --no-cache-dir -r requirements.txt
