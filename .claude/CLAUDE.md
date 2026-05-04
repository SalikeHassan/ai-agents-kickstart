# streamiq-ai — Python Architecture Rules

## Naming — Python Specific
Classes: PascalCase.
Methods and functions: snake_case verbs.
Variables: snake_case nouns.
Private attributes: single underscore prefix.
Constants: UPPER_SNAKE_CASE.
Examples: get_recommendations, fetch_content, MAX_TURNS

## Type Rules
Request models: Pydantic BaseModel classes.
Response models: Pydantic BaseModel classes.
Constants: module level UPPER_SNAKE_CASE.

## Agent Rules
Claude is infrastructure — never business logic.
All agent calls go through orchestrator.py.
Max turns and budget always set — never unlimited.
Handle all ResultMessage subtypes — never assume success.
