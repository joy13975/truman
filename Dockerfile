FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends bash chromium xauth x11-utils xvfb xdotool python3-tk libseccomp2 fonts-dejavu-core ca-certificates ffmpeg pulseaudio pulseaudio-utils && rm -rf /var/lib/apt/lists/*
RUN uv pip install --system --no-cache 'mcp==1.26.0' 'httpx==0.28.1' 'uvicorn==0.40.0' 'playwright==1.65.2' pillow pyte
ARG TARGETARCH
ADD --checksum=sha256:0a0429ab94b2a9ad398f1ebfbf55fc764a0d6ac885cb2ea113833cb823ed0b3d https://github.com/anomalyco/opencode/releases/download/v2.6.0/opencode-linux-arm64.tar.gz /tmp/oc.tar.gz
RUN tar xzf /tmp/oc.tar.gz -C /usr/local/bin opencode && rm /tmp/oc.tar.gz && opencode --version
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt

FROM base
COPY truman /opt/truman
COPY skill/SKILL.md /opt/SKILL.md
ENTRYPOINT ["python","-u","-m","truman.runner"]
