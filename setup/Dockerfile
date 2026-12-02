FROM python:3.14-slim

RUN apt-get update && apt-get install -y --no-install-recommends curl unzip && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY download_kelmarsh.sh setup/run.sh ./
COPY preprocessing/ preprocessing/
COPY ml/ ml/
COPY replayer/ replayer/
COPY twin/ twin/

CMD ["bash", "run.sh"]
