import json
import re
from typing import Any, Dict, List, Optional, Type, Union

from langchain_core.messages import AIMessage
from toon import decode as toon_decode

from .data_model import ThoughtfulResponse


def parse_sections(response: Union[str, AIMessage]) -> Dict[str, str]:
    """Parse sections from the response based on expected section headers.

    Args:
        response: The input response to parse.
        expected_sections: A list of expected section headers.
    Returns:
        A dictionary mapping section headers to their corresponding content.
    """
    # Create a dictionary to store the parsed sections
    sections = {}
    if isinstance(response, AIMessage):
        response = response.content

    # Find all sections using regex pattern that matches opening and closing tags
    pattern = r"<(\w+)>(.*?)</\1>"
    matches = re.findall(pattern, response, re.DOTALL)

    # Process each match and add to sections dictionary
    for tag, content in matches:
        # Strip whitespace from content
        sections[tag] = content.strip()

    return sections


def parse_json(
    response: Union[str, AIMessage], data_schema: Optional[Type] = None
) -> Dict[str, Any] | Type:
    """Extract and parse JSON object from the response.

    Args:
        response: The input response containing a JSON object.
        data_schema: Optional Pydantic model to validate against.
    Returns:
        The parsed JSON object as a dictionary or validated model instance.
    """
    try:
        if isinstance(response, AIMessage):
            response = response.content

        # First try to find JSON content between ```json and ``` markers
        json_pattern = r"```json\s*(.*?)\s*```"
        json_match = re.search(json_pattern, response, re.DOTALL)

        if json_match:
            response = json_match.group(1).strip()
        else:
            # If no full markdown block, clean up any partial markers
            response = response.strip()

            # Remove ```json or ``` at the start
            if response.startswith("```json"):
                response = response[7:].strip()  # Remove ```json
            elif response.startswith("```"):
                response = response[3:].strip()  # Remove ```

            # Remove ``` at the end
            if response.endswith("```"):
                response = response[:-3].strip()

        # Parse JSON and filter out None values
        parsed_json = json.loads(response)

        if data_schema:
            if parsed_json:
                return data_schema(**parsed_json)
            else:
                return None

        return {k: v for k, v in parsed_json.items() if v is not None}

    except json.JSONDecodeError as e:
        raise ValueError(f"Failed to parse JSON: {e}\nContent: {response[:200]}...")


def parse_thoughts(text: str) -> List[str]:
    """Parse the thoughts and result from the text.

    Args:
        text: The input text containing <think> and <result> sections.
    Returns:
        A list containing the thoughts and the result JSON object.
    """
    return [t for t in text.split("\n") if t.strip()]


def parse_output_with_thinking(
    text: str, thinking_token="THINKING"
) -> ThoughtfulResponse[str]:
    """Extract reasoning from the text within <reasoning> tags.

    Args:
        text: The input text containing reasoning.
    """
    # Look for THINKING: and FINAL_OUTPUT: pattern
    thinking_pattern = rf"{thinking_token}:\s*(.*?)\s*FINAL_OUTPUT:\s*(.*)"
    match = re.search(thinking_pattern, text, re.DOTALL)

    if match:
        reasoning = match.group(1).strip()
        result = match.group(2).strip()
    else:
        raise ValueError(
            f"Failed to parse reasoning and result from the response: {text}"
        )

    return ThoughtfulResponse(reasoning=reasoning.split("\n"), result=result)


def parse_toon(toon_str: str, data_schema=None):
    """Parse TOON format string to Python object.

    Args:
        toon_str: TOON formatted string
        data_schema: Optional Pydantic model class for validation

    Returns:
        Validated Pydantic model instance if data_schema provided, else dict
    """
    if toon_str == "{}":
        return None
    # Decode TOON to dict
    if toon_str.startswith("```toon"):
        toon_str = toon_str[7:].strip()  # Remove ```toon
    elif toon_str.startswith("```"):
        toon_str = toon_str[3:].strip()  # Remove ```

    if toon_str.endswith("```"):
        toon_str = toon_str[:-3].strip()

    lines = toon_str.split("\n")
    cleaned_lines = [line for line in lines if line.strip() != ""]
    toon_str = "\n".join(cleaned_lines)

    # Fix keywords count mismatch
    def fix_keywords_count(match):
        values = match.group(1)
        actual_count = len([v for v in values.split(",") if v.strip()])
        return f"keywords[{actual_count}]:{values}"

    toon_str = re.sub(r"keywords\[\d+\]:(.+)", fix_keywords_count, toon_str)

    json_obj = toon_decode(toon_str)

    # Fix if any attribute is an int/float
    if isinstance(json_obj, dict) and "attributes" in json_obj:
        attrs = json_obj["attributes"]
        if isinstance(attrs, dict):
            for key, attr in attrs.items():
                if isinstance(attr, dict) and "value" in attr:
                    if isinstance(attr["value"], (int, float)):
                        attr["value"] = str(attr["value"])

    # Validate with Pydantic schema if provided
    if data_schema:
        if json_obj:
            return data_schema(**json_obj)
        else:
            return None

    return json_obj
