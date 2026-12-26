FROM python:3.13-slim
WORKDIR /srv
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY data data
COPY tests tests
COPY app app
RUN useradd ops && mkdir state && chown ops state
USER ops
ENV PYTHONUNBUFFERED=1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
