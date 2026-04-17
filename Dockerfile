FROM python:3.12-slim-trixie
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ADD . /app
WORKDIR /app
RUN uv sync

COPY .env.example .env

ARG REVIEWBOARD_USER
ARG REVIEWBOARD_PASS
RUN test -n "$REVIEWBOARD_USER" || (echo "ERROR: REVIEWBOARD_USER build argument is required" && exit 1)
RUN test -n "$REVIEWBOARD_PASS" || (echo "ERROR: REVIEWBOARD_PASS build argument is required" && exit 1)
RUN echo "\n" >> .env
RUN echo "username=\"$REVIEWBOARD_USER\"" >> .env
RUN echo "password=\"$REVIEWBOARD_PASS\"" >> .env

EXPOSE 9001

CMD uv run main.py
