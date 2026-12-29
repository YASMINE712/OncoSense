FROM python:3.11-slim
WORKDIR /app
COPY interop/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home oncosense && mkdir /state && chown oncosense /state
COPY interop /app/interop
USER oncosense
EXPOSE 8000
CMD ["uvicorn", "interop.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
