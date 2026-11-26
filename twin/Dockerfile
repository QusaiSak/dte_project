FROM python:3.14-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY preprocessing/ preprocessing/
COPY ml/ ml/
COPY replayer/ replayer/
COPY twin/ twin/

CMD ["python", "-u", "-m", "twin.run"]
