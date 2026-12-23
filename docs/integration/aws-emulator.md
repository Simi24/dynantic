# AWS Emulator Testing

[AWS Emulator](https://github.com/aws/aws-emulator) is AWS's own local emulator. Dynantic runs its integration tests against it, sync and async.

Follow the [AWS guide](https://docs.aws.amazon.com/emulator/latest/userguide/getting-started.html) to start it. It listens on `https://127.0.0.1:9297` and writes its credentials and CA certificate to `~/.aws/emulator/9297/`. Requests must be signed with those credentials.

## Configure Dynantic

Point the AWS SDK at the emulator with environment variables; both the sync and the async clients honor them:

```bash
export AWS_ENDPOINT_URL=https://127.0.0.1:9297
export AWS_SHARED_CREDENTIALS_FILE=~/.aws/emulator/9297/emulator_credentials
export AWS_CA_BUNDLE=~/.aws/emulator/9297/ca.pem
export AWS_DEFAULT_REGION=eu-west-1
```

```python
from dynantic import create_async_client, set_async_client

user = User.get("user-123")  # sync: nothing else to configure

async with create_async_client() as client:
    set_async_client(client)
    user = await User.aget("user-123")
```

## Good to Know

- State is kept in memory: restarting the emulator gives you a clean slate.
- Opt-in regions, such as `eu-south-1`, are refused as on a new AWS account.
- Table creation is asynchronous. The default boto3 waiter polls every 20 seconds, so pass `WaiterConfig={"Delay": 1}` in tests.
- Zip Lambda functions cannot load compiled extensions, so Pydantic does not import there ([#706](https://github.com/aws/aws-emulator/issues/706)). Run your function on the official Lambda image instead, as `docker-compose.yaml` does in the Dynantic repository.
