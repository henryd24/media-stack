FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir flask==3.0.3 requests==2.32.3 gunicorn==22.0.0
COPY app.py .
COPY static static
USER 1000:1000
EXPOSE 8099
CMD ["gunicorn", "-b", "0.0.0.0:8099", "-w", "1", "--threads", "4", "--timeout", "90", "app:app"]
