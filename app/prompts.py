"""
Delimited prompt templates
"""

TRIAGE_PROMPT = """
Please analyze the following GitHub issue and provide a triage assessment.

Issue Title: {title}
Issue Body: {body}
Labels: {labels}

Provide your assessment in the following JSON format:
{{
  "classification": "bug|documentation|feature|other",
  "priority": "high|medium|low",
  "recommendation": "implement|review|pause|cancel",
  "reasoning": "Brief explanation of your assessment"
}}
"""

IMPLEMENTATION_PROMPT = """
Please implement a fix for the following GitHub issue.

Issue Title: {title}
Issue Body: {body}
Labels: {labels}

Requirements:
1. Follow the Superset contribution guidelines
2. Include appropriate tests
3. Update documentation if needed
4. Ensure all existing tests pass

Your PR must include "Closes #{issue_number}" in the description.
"""
