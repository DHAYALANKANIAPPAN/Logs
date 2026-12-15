FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app/agent
ENV PYTHONPATH=/app

EXPOSE 9877
CMD ["python", "-m", "agent.main"]
