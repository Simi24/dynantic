# The real Lambda runtime image, served by its Runtime Interface Emulator (RIE).
# AWS Emulator runs zip functions without compiled extensions, which pydantic needs:
# https://github.com/aws/aws-emulator/issues/706
FROM public.ecr.aws/lambda/python:3.13
COPY pyproject.toml README.md LICENSE /src/
COPY dynantic /src/dynantic
RUN pip install --no-cache-dir "/src[async]" fastapi mangum
COPY tests/lambda_app/handler.py ${LAMBDA_TASK_ROOT}/
CMD ["handler.handler"]
