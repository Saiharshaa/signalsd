FROM python:3.12-slim
RUN useradd --system --create-home signalsd && mkdir /data && chown signalsd /data
WORKDIR /app
COPY pyproject.toml ./
COPY signalsd ./signalsd
RUN pip install --no-cache-dir ".[study]"
USER signalsd
ENV SIGNALSD_DB=/data/signalsd.db
VOLUME /data
ENTRYPOINT ["signalsd"]
CMD ["poll"]
