FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir aiohttp==3.14.5 aiomqtt==2.4.0 tzdata
COPY frame_storage.py sync.py control.py dashboard.py language.py es.json .
USER 1000:1000
ENTRYPOINT ["python","-Bu","sync.py"]
