"""Read-only MCP tools and a synchronous adapter for the CLI controller."""

import argparse
import sys
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta

from anyio.from_thread import start_blocking_portal
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from migration_knowledge import DEFAULT_DB, Knowledge


class Results(BaseModel):
    records: list[dict]
    metadata: dict = Field(default_factory=dict)


@asynccontextmanager
async def _connect(path):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "migration_mcp", "--db", str(path)],
        cwd=str(DEFAULT_DB.parent.parent),
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=10)) as session:
            await session.initialize()
            available = {tool.name for tool in (await session.list_tools()).tools}

            async def lookup(tool, arguments):
                if tool not in available:
                    raise RuntimeError(f"Unknown MCP tool: {tool}")
                result = await session.call_tool(tool, arguments)
                if result.isError or result.structuredContent is None:
                    raise RuntimeError(f"MCP lookup failed: {tool}")
                return Results.model_validate(result.structuredContent)

            yield lookup


@contextmanager
def connect(path):
    with start_blocking_portal() as portal:
        with portal.wrap_async_context_manager(_connect(path)) as lookup:
            def call(tool, arguments, *, details=False):
                result = portal.call(lookup, tool, arguments)
                return result.model_dump() if details else result.records
            yield call


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=DEFAULT_DB, help="An initialized migration knowledge database")
    args = parser.parse_args()
    store = Knowledge(args.db)
    server = FastMCP("python-migration-knowledge", log_level="WARNING")

    @server.tool()
    def search_migration_docs(
        query: str, dependency: str, source_version: str, target_version: str, mode: str | None = None,
    ) -> Results:
        """Retrieve version-filtered guidance using bm25, vector or hybrid RRF; return provenance and ranks."""
        found = store.search_with_metadata(query[-14000:], dependency, source_version, target_version, mode)
        return Results(**found)

    @server.tool()
    def recall_verified_migrations(
        query: str, package: str, dependency: str, source_version: str, target_version: str,
    ) -> Results:
        """Retrieve limited summaries from independently accepted migrations."""
        return Results(records=store.recall(query[-14000:], package, dependency, source_version, target_version))

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
