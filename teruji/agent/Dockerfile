FROM python:3.13-slim
RUN pip install --no-cache-dir claude-agent-sdk==0.2.193 && useradd -m -u 1000 agent
COPY runner.py keyproxy.py /opt/
USER agent
WORKDIR /work
