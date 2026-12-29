# A small stand-in for the system image: a real SQLite database, the password
# line of the first start, a "recording" every second, a health check.
FROM debian:12
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends python3 >/dev/null && rm -rf /var/lib/apt/lists/*
ARG V
ENV STANDIN_VERSION=$V
COPY app.py /app.py
HEALTHCHECK --interval=2s --start-period=300s --start-interval=1s --retries=3 CMD test -f /tmp/healthy
CMD ["python3", "-u", "/app.py"]
