FROM python:3.13-alpine
WORKDIR /app
COPY *.py brokers.json countries.json icon.png app.css app.js ./
RUN addgroup -S shutline && adduser -S -G shutline shutline
ENV PYTHONUNBUFFERED=1
CMD ["python", "/app/server.py"]
