"""Manage the graph agents' prompts in Phoenix's prompt registry.

    python -m agent_evals.phoenix_prompts seed # register the current prompts in phoenix as "Production"
    python -m agent_evals.phoenix_prompts push route --tag staging -m "Tighten mixed stock/order rule" # push a prompt change / version as "staging"

seed (once): imports every prompt in src.prompts.registry.PROMPTS as inventory-<name> and tags
that version "production". Running it again adds new versions.

Iterating on a prompt:
1. Edit its constant in src/prompts, then push it: a new version of inventory-<name> with the
   constant's text and -m as its description, tagged --tag (default "staging"). 
   
   In the UI instead:
   Prompts → the prompt → Open in playground → edit → Save (same name) → Versions → tag it.
   Always fill the version's description: it is the version's only commit message.
   
2. Run the experiment once per tag, e.g. for the route prompt:
       PROMPT_SOURCE=phoenix PROMPT_TAG_ROUTE=production python -m agent_evals.run_phoenix regression --name baseline
       PROMPT_SOURCE=phoenix PROMPT_TAG_ROUTE=staging    python -m agent_evals.run_phoenix regression --name route-v2
3. Compare the two experiments in Phoenix case by case.
4. Promote: promote() moves "production" to the candidate (a tag name is unique per prompt);
   check the Versions tab, then copy the text into the constant in src/prompts and commit, so
   the fallback and the registry agree.
   Discard: leave the version (the history is immutable) and tag the next candidate "staging".
"""

import argparse

from dotenv import load_dotenv
from phoenix.client import Client
from phoenix.client.types import PromptVersion

from src.config import Settings
from src.prompts.registry import PROMPTS

load_dotenv()


def _version(text: str, description: str) -> PromptVersion:
    return PromptVersion(
        [{"role": "system", "content": text}],
        model_name=Settings().model.removeprefix("groq/"),
        model_provider="GROQ",
        template_format="NONE",
        description=description,
    )


def seed(client: Client):
    for name, text in PROMPTS.items():
        version = client.prompts.create(
            name=f"inventory-{name}",
            prompt_description=f"System prompt for the {name} agent",
            version=_version(text, "Initial import from src/prompts"),
        )
        client.prompts.tags.create(prompt_version_id=version.id, name="production",
                                   description="Current baseline")
        print(name, version.id)


def push(client: Client, name: str, tag: str, description: str):
    """A new version of inventory-<name> with the prompt's constant as its text, tagged tag."""
    version = client.prompts.create(name=f"inventory-{name}",
                                    version=_version(PROMPTS[name], description))
    client.prompts.tags.create(prompt_version_id=version.id, name=tag)
    print(name, tag, version.id)


def promote(client: Client, version_id: str):
    """Moves the prompt's "production" tag to this version."""
    client.prompts.tags.create(prompt_version_id=version_id, name="production")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed", help="Import every prompt and tag it production")
    push_parser = commands.add_parser("push", help="Push one edited prompt as a new version")
    push_parser.add_argument("name", choices=list(PROMPTS))
    push_parser.add_argument("--tag", default="staging")
    push_parser.add_argument("-m", "--message", required=True,
                             help="The version's description: its commit message")
    args = parser.parse_args(argv)
    if args.command == "seed":
        seed(Client())
    else:
        push(Client(), args.name, args.tag, args.message)


if __name__ == "__main__":
    main()
