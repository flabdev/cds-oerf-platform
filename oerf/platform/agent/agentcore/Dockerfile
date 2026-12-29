FROM mirror.gcr.io/library/python:3.12-slim-bookworm@sha256:413bab3bc2e1bc14f71d29c71d145ea22d68feec25963f766508908417faec71
WORKDIR /app

# The runtime speaks Bedrock through Strands and reads the two tables through
# boto3. Pydantic is pinned explicitly because the classifier imports it
# directly for the constrained structured-output schema. The base image is
# digest-pinned and pulled through the public GCR mirror to avoid ECR Public's
# anonymous download quota.
RUN pip install --no-cache-dir "boto3>=1.34,<2" "strands-agents>=1.0" "pydantic>=2,<3"

# The repo root is the build context. Only the modules the runtime imports are
# copied: the shared evidence policy and analysis, the sanitized X-Ray trace,
# the tenant configuration resolver, the DynamoDB item helpers it reads
# through, and the packaged domain defaults.
COPY oerf/__init__.py /app/oerf/__init__.py
COPY oerf/platform/__init__.py /app/oerf/platform/__init__.py
COPY oerf/platform/evidence/ /app/oerf/platform/evidence/
COPY oerf/platform/observability/ /app/oerf/platform/observability/
COPY oerf/platform/storage/ /app/oerf/platform/storage/
COPY oerf/platform/tenancy/ /app/oerf/platform/tenancy/
# The package init imports the workflow modules, which this image does not
# ship. An empty file keeps python -m from loading them.
RUN mkdir -p /app/oerf/platform/agent && touch /app/oerf/platform/agent/__init__.py
COPY oerf/platform/agent/agentcore/app.py /app/oerf/platform/agent/agentcore/app.py
COPY oerf/platform/agent/agentcore/decision.py /app/oerf/platform/agent/agentcore/decision.py
COPY oerf/platform/agent/agentcore/advisory.py /app/oerf/platform/agent/agentcore/advisory.py
COPY oerf/platform/agent/agentcore/classifier.py /app/oerf/platform/agent/agentcore/classifier.py
COPY domains/ /app/domains/
COPY sim/ /app/sim/

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONPATH=/app
EXPOSE 8080
USER nobody
CMD ["python", "-m", "oerf.platform.agent.agentcore.app"]
