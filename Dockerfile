FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml ./
COPY supagent ./supagent
RUN pip install --no-cache-dir .
COPY config/config.example.yaml ./config/config.example.yaml
COPY wissen ./wissen
RUN useradd --uid 1000 app && mkdir -p data && chown app data
USER app
CMD ["sh", "-c", "supagent import --if-empty wissen/beispiel.yaml && exec supagent serve"]
