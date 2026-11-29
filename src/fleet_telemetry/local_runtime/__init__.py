from dataclasses import dataclass


@dataclass
class LocalLambdaContext:
    """Minimal Lambda context object accepted by AWS Lambda Powertools decorators."""

    function_name: str
    memory_limit_in_mb: int = 512
    aws_request_id: str = "local"

    @property
    def invoked_function_arn(self) -> str:
        """Return a fake ARN for the locally invoked function.

        Returns:
            ARN in the ``local`` region with a zero account id.
        """
        return f"arn:aws:lambda:local:000000000000:function:{self.function_name}"
