"""dcmod's own user-visible strings, in English, French and German.

`T(name)` is the lazy reference used by `dcmod.menu` / `dcmod.console`; the
English text here is both its default and the `en` table. Settings pages are
keyed `DCMOD_SETTING_<NAME>` (label) and `DCMOD_SETTING_<NAME>_DOC`
(description); their English text comes from the setting itself, so only
other languages list them.
"""
from __future__ import annotations

from typing import Any

from dcmod import lang

EN: dict[str, str] = {
    "DCMOD_PAGE_TITLE": "dcmod",
    "DCMOD_PAGE_DESCRIPTION": "Core library settings",
    "MENU_MODS_TITLE": "Mods",
    "MENU_MODS_ONE": "{count} mod page",
    "MENU_MODS_MANY": "{count} mod pages",
    "MENU_PAGE_FAILED": "This page failed to build; see the log.",
    "CONSOLE_USAGE": "usage: {usage}",
    "CONSOLE_UNCLOSED_QUOTE": "/{name}: unclosed {quote} quote, the rest of the line is one argument",
    "CONSOLE_NOT_FOUND": 'Command not found "{name}"',
    "CONSOLE_ERR_NOT_INT": "{value} is not an integer",
    "CONSOLE_ERR_NOT_NUMBER": "{value} is not a number",
    "CONSOLE_ERR_NOT_BOOL": "{value} is not a boolean (use true/false, yes/no, on/off or 1/0)",
    "CONSOLE_ERR_NOT_ONE_OF": "{value} is not one of: {choices}",
    "CONSOLE_ERR_UNKNOWN_OPTION": "unknown option {option} (options: {known}; "
                                  "put -- before an argument that starts with --)",
    "CONSOLE_ERR_NEEDS_VALUE": "{option} needs a value ({type})",
    "CONSOLE_ERR_MISSING": "missing {names}",
    "CONSOLE_ERR_TOO_MANY": "too many arguments (takes {takes}, got {got}; unexpected: {extra})",
    "KEY_UNBOUND": "not bound",
    "KEY_CODE": "Key {code}",
    "KEY_PAD_BUTTON": "Button {code}",
    "KEY_SUB_KEYBOARD": "Keyboard: {binding}",
    "KEY_SUB_GAMEPAD": "Gamepad: {binding}",
    "KEY_ALSO": "{binding} (also: {names})",
    "KEY_PRESS_KEY": "Press a key... (Esc cancels, Backspace clears)",
    "KEY_PRESS_BUTTON": "Press a button... (Esc cancels)",
}

# Machine-assisted, needs review by a native speaker.
FR: dict[str, str] = {
    "DCMOD_PAGE_DESCRIPTION": "Réglages de la bibliothèque de base",
    "MENU_MODS_TITLE": "Mods",
    "MENU_MODS_ONE": "{count} page de mod",
    "MENU_MODS_MANY": "{count} pages de mods",
    "MENU_PAGE_FAILED": "Cette page n'a pas pu être construite ; voir le journal.",
    "CONSOLE_USAGE": "usage : {usage}",
    "CONSOLE_UNCLOSED_QUOTE": "/{name} : guillemet {quote} non fermé, le reste de la ligne forme un seul argument",
    "CONSOLE_NOT_FOUND": 'Commande introuvable « {name} »',
    "CONSOLE_ERR_NOT_INT": "{value} n'est pas un entier",
    "CONSOLE_ERR_NOT_NUMBER": "{value} n'est pas un nombre",
    "CONSOLE_ERR_NOT_BOOL": "{value} n'est pas un booléen (utilisez true/false, yes/no, on/off ou 1/0)",
    "CONSOLE_ERR_NOT_ONE_OF": "{value} ne fait pas partie de : {choices}",
    "CONSOLE_ERR_UNKNOWN_OPTION": "option inconnue {option} (options : {known} ; "
                                  "mettez -- avant un argument qui commence par --)",
    "CONSOLE_ERR_NEEDS_VALUE": "{option} attend une valeur ({type})",
    "CONSOLE_ERR_MISSING": "manquant : {names}",
    "CONSOLE_ERR_TOO_MANY": "trop d'arguments (attendus : {takes}, reçus : {got} ; en trop : {extra})",
    "DCMOD_SETTING_INGAME_LOGS": "Journaux en jeu",
    "DCMOD_SETTING_INGAME_LOGS_DOC": "Affiche les journaux de dcmod et des autres mods dans la console de debug du jeu.",
    "DCMOD_SETTING_LOG_COLOR": "Couleur des journaux",
    "DCMOD_SETTING_LOG_COLOR_DOC": "Couleur par défaut des messages de debug des mods.",
    "DCMOD_SETTING_CUSTOM_BUILD_TEXT": "Texte de version personnalisé",
    "DCMOD_SETTING_CUSTOM_BUILD_TEXT_DOC": "Ajoute `globals.BUILD_TEXT` à la version affichée dans le menu principal.",
    "DCMOD_SETTING_REMOVE_NEWS": "Retirer les actualités",
    "DCMOD_SETTING_REMOVE_NEWS_DOC": "Retire le logo de mise à jour et la publicité en haut à droite du menu principal.",
    "DCMOD_SETTING_HIDE_CONTROLLER_WARNING": "Masquer l'avertissement manette",
    "DCMOD_SETTING_HIDE_CONTROLLER_WARNING_DOC": "Masque l'avertissement « nous recommandons de jouer avec une manette » du menu principal.",
    "DCMOD_SETTING_SKIP_LOGOS": "Passer les logos",
    "DCMOD_SETTING_SKIP_LOGOS_DOC": "Passe les écrans de logos des studios au démarrage.",
    "DCMOD_SETTING_BLOCK_SCORE_SUBMISSION": "Bloquer l'envoi des scores",
    "DCMOD_SETTING_BLOCK_SCORE_SUBMISSION_DOC": "N'envoie jamais de scores aux classements en ligne (les parties moddées les fausseraient).",
    "DCMOD_SETTING_GAME_DEBUG_COMMANDS": "Commandes de debug du jeu",
    "DCMOD_SETTING_GAME_DEBUG_COMMANDS_DOC": "Ajoute les commandes de debug du jeu à la console (`goto`, `gold`, `cells`, `tiers`, ...). Elles modifient les parties et les sauvegardes ; l'envoi des scores est bloqué tant que ce réglage est actif. Lu au démarrage.",
    "DCMOD_SETTING_MIRROR_LOGS_TO_CONSOLE": "Copier les journaux dans la console",
    "DCMOD_SETTING_MIRROR_LOGS_TO_CONSOLE_DOC": "Copie les journaux `hlmod.*` dans la console de debug du jeu.",
    "DCMOD_SETTING_RUN_WORKSHOP_SCRIPTS": "Scripts hlmod des mods Workshop",
    "DCMOD_SETTING_RUN_WORKSHOP_SCRIPTS_DOC": "Laisse les mods du Steam Workshop exécuter des scripts hlmod (`hlmod/*.hx` dans le dossier du mod). ATTENTION : ce sont des scripts tiers. Activer ce réglage permet à chaque mod Workshop activé qui en fournit un d'exécuter du code à chaque événement du jeu, avec un accès complet aux objets du jeu qu'il reçoit, pendant toute la session et pas seulement à la génération d'un niveau. hlmod ne les isole pas. N'activez ce réglage que si vous faites confiance à tous les mods Workshop auxquels vous êtes abonné. Lu au démarrage.",
    "KEY_UNBOUND": "non assignée",
    "KEY_CODE": "Touche {code}",
    "KEY_PAD_BUTTON": "Bouton {code}",
    "KEY_SUB_KEYBOARD": "Clavier : {binding}",
    "KEY_SUB_GAMEPAD": "Manette : {binding}",
    "KEY_ALSO": "{binding} (aussi : {names})",
    "KEY_PRESS_KEY": "Appuyez sur une touche... (Échap annule, Retour arrière efface)",
    "KEY_PRESS_BUTTON": "Appuyez sur un bouton... (Échap annule)",
}

# Machine-assisted, needs review by a native speaker. Only the key-binding texts are translated so far.
DE: dict[str, str] = {
    "KEY_UNBOUND": "nicht belegt",
    "KEY_CODE": "Taste {code}",
    "KEY_PAD_BUTTON": "Knopf {code}",
    "KEY_SUB_KEYBOARD": "Tastatur: {binding}",
    "KEY_SUB_GAMEPAD": "Controller: {binding}",
    "KEY_ALSO": "{binding} (auch: {names})",
    "KEY_PRESS_KEY": "Taste drücken... (Esc bricht ab, Rücktaste löscht)",
    "KEY_PRESS_BUTTON": "Knopf drücken... (Esc bricht ab)",
}



def T(name: str, **params: Any) -> lang.LazyText:
    """dcmod's own lazy text `name`, English by default."""
    return lang.key(name, EN[name], **params)


lang.add(EN, "en")
lang.add(FR, "fr")
lang.add(DE, "de")
