# A small stand-in for the system image: a real SQLite database, the real
# storage of the action log, the password line of the first start, a
# "recording" every second, a health check. run-fast.sh and run-lab.sh put
# storage.py into the build context.
FROM debian:12
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends python3 python3-pip >/dev/null && rm -rf /var/lib/apt/lists/*
RUN pip install -q --break-system-packages --root-user-action=ignore filelock==3.16.1
COPY app.py storage.py /app/
# build-kit.sh refuses an image without the licence collector
COPY collect.py /opt/frigate/licenses/
RUN mkdir -p /app/frigate && touch /app/frigate/__init__.py \
 && printf 'CONFIG_DIR = "/config"\nREGEX_URL_USERINFO = r"(?<=://)[^/@]*(?=@)"\n' > /app/frigate/const.py
ARG V
ENV STANDIN_VERSION=$V
HEALTHCHECK --interval=2s --start-period=300s --start-interval=1s --retries=3 CMD test -f /tmp/healthy
CMD ["python3", "-u", "/app/app.py"]
