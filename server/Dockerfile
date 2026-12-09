FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt
COPY models ./models
COPY shahed ./shahed
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "shahed", "--host", "0.0.0.0", "--port", "8098", "--match-port", "8099", "--data", "/data", "--bulk", "/bulk", "--fw", "/fw", "--dl", "/dl"]
