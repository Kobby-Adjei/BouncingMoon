# BouncingMoon hub. On Railway: set the service's Root Directory to `relay`, attach a Volume at /data, and
# set RELAY_ADMIN_TOKEN as a variable (used once, to claim the hub). The lab's files are read here: poppler pulls a
# PDF's text and first page, ffmpeg strips a photo's location data and makes the preview an agent looks at.
FROM python:3.12-slim
WORKDIR /app

# ffmpeg, poppler (reads PDFs) and ssh (runs on a person's own server, sshbox.py). The build stops here if one is missing.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg poppler-utils openssh-client \
 && rm -rf /var/lib/apt/lists/* \
 && command -v ffmpeg && command -v ffprobe \
 && command -v pdftotext && command -v pdftoppm && command -v ssh

RUN pip install --no-cache-dir fastapi==0.164.0 uvicorn==0.54.0 cryptography==50.0.1 anthropic==2.14.0 openai==3.60.0 modal==1.6.4 detect-secrets==1.5.0 nbformat==5.10.4

COPY __init__.py s3.py blobstore.py hub.py talk.py connector.py files.py people.py oauth.py webauthn.py vault.py providers.py backup.py offsite.py experiments.py labs.py memory.py share.py tasks.py hosted.py literature.py provenance.py hypotheses.py research.py campaigns.py sandbox.py hfjobs.py lambdacloud.py lambdaboot.py directboot.py sshbox.py modelcache.py datasources.py remote.py record.py planted.py receipt.py modelcalls.py openrouter.py ownmodel.py choose.py keys.py fetchok.py papers.py arxiv_html.py notebook.py readonly.py chartform.py cells.py cellnotes.py comments.py lineage.py push.py needs.py ideas.py show.py autopilot.py datacheck.py narrate.py imports.py loop.py rules.py watchdog.py person_mcp.py spoken.py quick.py cli.py cli.sig.json chain.py drawing.py questions.py report.py vote.py /app/relay/
COPY logos/*.svg /app/relay/logos/
COPY notebook_export.py /app/relay/
COPY skills/ /app/relay/skills/
COPY web/ /app/relay/web/
ENV RELAY_DATA=/data PYTHONUNBUFFERED=1
EXPOSE 8787
# Railway injects $PORT; default to 8787 elsewhere
CMD ["sh", "-c", "exec uvicorn relay.hub:app --host 0.0.0.0 --port ${PORT:-8787} --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 10"]
