"""The paper pipeline: validate, extract, language, translate, chunk, outline, memory graph.

The stage functions here are pure (no database), so the CLI can run them on files and the web
worker can run the same code and save the results in the database.
"""
