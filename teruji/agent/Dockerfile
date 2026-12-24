FROM python:3.13-slim
RUN pip install --no-cache-dir claude-agent-sdk==0.2.193
ARG USER_ID=1000
RUN useradd -o -l -m -u $USER_ID agent
COPY runner.py keyproxy.py /opt/
USER agent
WORKDIR /work
