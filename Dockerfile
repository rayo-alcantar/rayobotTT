FROM python:3.12-slim-bookworm

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      libmpv2 \
      gettext \
      ffmpeg \
      pulseaudio \
      curl \
      ca-certificates \
      p7zip-full \
      unzip \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh && \
    ln -sf /usr/local/bin/deno /usr/bin/deno && \
    deno --version

RUN sed -i 's/^\(\s*load-module\s\+module-udev-detect\)\(.*\)$/\1 tsched=0\2/' /etc/pulse/default.pa && \
    sed -i 's/^\(\s*load-module\s\+module-udev-detect\)\(.*\)$/\1 tsched=0\2/' /etc/pulse/system.pa && \
    printf '\n### RayoBotTT: null sink for TeamTalk\nload-module module-null-sink sink_name=rayobot_null sink_properties=device.description=RayoBotTTNull\nset-default-sink rayobot_null\n' >> /etc/pulse/default.pa

RUN useradd --system -ms /bin/bash rayobot
USER rayobot
WORKDIR /home/rayobot

COPY --chown=rayobot:rayobot requirements.txt .
RUN pip install --no-cache-dir --user --upgrade -r requirements.txt

COPY --chown=rayobot:rayobot . .
RUN python3 tools/ttsdk_downloader.py && \
    python3 tools/compile_locales.py && \
    chmod +x ./RayoBotTT.sh

CMD ["sh", "-c", "rm -rf /tmp/pulse-* /tmp/rayobot-pulseaudio.* 2>/dev/null || true; pulseaudio --daemon --exit-idle-time=-1 >/tmp/rayobot-pulseaudio.stdout 2>/tmp/rayobot-pulseaudio.stderr || { cat /tmp/rayobot-pulseaudio.stderr; exit 1; }; sleep 2; exec ./RayoBotTT.sh -c data/config.json --cache data/RayoBotTTCache.dat --log data/RayoBotTT.log"]
