FROM python:3.11-slim

WORKDIR /app

COPY pyproject.toml README.md /app/
COPY multimodel_runtime /app/multimodel_runtime

RUN pip install --no-cache-dir .

EXPOSE 9000

ENTRYPOINT ["multimodel-runtime"]
CMD ["serve", "--config", "/app/config/fleet.yaml", "--host", "0.0.0.0", "--port", "9000"]

