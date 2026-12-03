"""Storage helpers shared by the ingestion consumers (write side) and the app services (read side).

Connection settings come from environment variables, see .env.example:
MONGODB_URI, MONGODB_DB, REDIS_URL, NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, ELASTICSEARCH_URL.
"""
