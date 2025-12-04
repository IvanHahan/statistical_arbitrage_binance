from langchain_core.runnables import RunnableLambda

from .data_model import ThoughtfulResponse
from .parsers import parse_json, parse_output_with_thinking, parse_toon


def chain_json_with_thinking(model, data_schema=None):
    return (
        model
        | parse_output_with_thinking
        | RunnableLambda(
            lambda response: ThoughtfulResponse(
                reasoning=response.reasoning,
                result=parse_json(response.result, data_schema),
            )
        )
    )


def chain_toon_with_thinking(model, data_schema=None):
    """Chain for parsing TOON format with thinking.

    Identical structure to chain_json_with_thinking, but uses parse_toon instead of parse_json.

    Args:
        model: Language model to use
        data_schema: Pydantic model class for final validation (optional)

    Returns:
        Chain that processes TOON format and returns ThoughtfulResponse
    """

    def parse_with_fallback(response):
        try:
            return ThoughtfulResponse(
                reasoning=response.reasoning,
                result=parse_toon(response.result, data_schema),
            )
        except Exception as e:
            # Log the raw output for debugging
            from loguru import logger

            logger.error(f"Failed to parse TOON. Error: {e}")
            logger.info(f"Raw TOON output:\n{response.result}")
            raise

    return model | parse_output_with_thinking | RunnableLambda(parse_with_fallback)


def chain_str_with_thinking(model):
    return model | parse_output_with_thinking
