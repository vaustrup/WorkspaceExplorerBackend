FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# HEPData archives can take longer to download than gunicorn's default timeout of 30s;
# the control socket (for gunicornc) is not used, and OpenShift's random user
# could not create it in its home directory anyway
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "wsgi:application", "--workers", "3", "--timeout", "300", "--no-control-socket"]

