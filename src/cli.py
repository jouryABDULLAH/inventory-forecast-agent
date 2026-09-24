"""One-shot local runner: python -m src.cli 'your question'."""

import argparse
import asyncio
import logging

from src.tracing import setup_tracing


async def run(prompt: str) -> None:
    # Imported after main() initializes tracing.
    from src.graph import build_graph

    graph = build_graph()
    result = await graph.ainvoke({"messages": [("user", prompt)]})
    print(result["messages"][-1].text)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    parser = argparse.ArgumentParser(description="Run the inventory planning agent.")
    parser.add_argument("prompt", help="Question or task for the agent")
    args = parser.parse_args()
    tracer_provider = setup_tracing()

    from langgraph.errors import GraphRecursionError

    try:
        asyncio.run(run(args.prompt))
    except ValueError as exc:
        parser.exit(2, f"Configuration or input error: {exc}\n")
    except GraphRecursionError:
        parser.exit(
            1, "Agent reached its step limit. Narrow the task or raise AGENT_RECURSION_LIMIT.\n"
        )
    finally:
        tracer_provider.force_flush()


if __name__ == "__main__":
    main()
