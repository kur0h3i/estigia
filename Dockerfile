FROM python:3.13-alpine
RUN apk add --no-cache arp-scan
WORKDIR /app
COPY estigia.py .
COPY static static
CMD ["python3", "estigia.py"]
