MOD_INFO = {
    "id": "{mod_id}",
    "name": "{mod_title}",
    "version": "0.1.0",
    "description": "Data-only Dead Cells tweaks.",
    "dependencies": ["dcmod>=0.2", "heaps>=0.3"],
}

from dcmod import console, data, lang
from heaps import cdb

RAPIER_NAME = "{MOD_ID}_RAPIER_NAME"


def initialize() -> None:
    # Text: a new key per language; `lang.key` is a lazy reference that resolves
    # in the language the game is using when it is shown.
    lang.add({RAPIER_NAME: "Sharper Rapier"})
    lang.add({RAPIER_NAME: "Rapière affûtée"}, language="fr")

    # A whole column of one row (`dcmod.data`): an item's `name` is a text key.
    data.modify("item", "Rapier", name=RAPIER_NAME)

    # One value inside a row, by path (`heaps.cdb`): the Rapier's first strike
    # hits harder (37 -> 50). The rest of the row is left alone.
    cdb.set("weapon", "Rapier", "strikeChain[0].power[0]", 50)


@console.command("{mod_id}", "Show the translated Rapier name")
def show() -> None:
    console.log(lang.key(RAPIER_NAME, default="Sharper Rapier"))
