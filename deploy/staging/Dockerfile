FROM python:3.12-slim@sha256:02108f5d322dd89f1c9e552442c25acb0543dfdbc455693a5599624f20d9155d
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY deploy/staging/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: -r /app/requirements.txt
RUN groupadd --gid 10001 msh && useradd --uid 10001 --gid 10001 --no-create-home msh && mkdir /state && chown msh:msh /state && chmod 0700 /state
COPY msh /app/msh
USER 10001:10001
ENTRYPOINT ["python","-m","msh.staging"]
