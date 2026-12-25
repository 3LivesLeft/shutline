FROM python:3.13-alpine
WORKDIR /app
COPY server.py triage.py brokers.json icon.png dashboard.css ./
RUN addgroup -S shutline && adduser -S -G shutline shutline
ENV PYTHONUNBUFFERED=1
CMD ["python", "/app/server.py"]
