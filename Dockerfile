FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY src/poe2_market/poe2_prices.py ./poe2_market/poe2_prices.py
COPY nas/*.py ./
RUN chmod 0444 *.py poe2_market/*.py
USER 3000:3000
CMD ["python","service.py"]
