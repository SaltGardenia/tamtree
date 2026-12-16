"""The core `tamtree.function_providers`: `https` and `aws_lambda`.

Cloud Run and Azure Functions ship as first-party plugins under `plugins/`.
"""

from tamtree_plugin_sdk import FunctionProvider

from tamtree_nodes.functions.aws_lambda import AwsLambdaProvider
from tamtree_nodes.functions.https import HttpsFunctionProvider

__all__ = ["FUNCTION_PROVIDERS", "AwsLambdaProvider", "HttpsFunctionProvider"]

#: The `tamtree.function_providers` entry-point target.
FUNCTION_PROVIDERS: list[FunctionProvider] = [HttpsFunctionProvider(), AwsLambdaProvider()]
