# -*- coding: utf-8 -*-
"""Repair decks duplicated before 16.0.0.0.17.

Deck.copy() never copied the cards (One2many `cards` has
copy=False), so duplicates made with the Duplicate button are
empty. For every empty deck whose name ends in "(cópia)"/"(copy)"
in some installed language, if exactly one other deck by the
same creator has the name without the suffix (in that language)
and has cards, copy those cards into the empty deck. Anything
ambiguous is left untouched. Idempotent: repaired decks are no
longer empty.
"""
import logging

from odoo import SUPERUSER_ID, api, exceptions

_logger = logging.getLogger(__name__)

_SUFFIXES = (" (cópia)", " (copy)")


def _base_name(name):
    for suffix in _SUFFIXES:
        if name and name.endswith(suffix):
            return name[: -len(suffix)]
    return None


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    Deck = env["carddecks.deck"].sudo()
    langs = env["res.lang"].sudo().search(
        [("active", "=", True)]).mapped("code") or ["en_US"]
    decks = Deck.search([])
    empty = decks.filtered(lambda d: not d.cards)
    with_cards = decks - empty
    for deck in empty:
        candidates = Deck.browse()
        for code in langs:
            base = _base_name(deck.with_context(lang=code).name)
            if not base:
                continue
            for other in with_cards:
                if other.id == deck.id:
                    continue
                if (other.creator_user_id.id
                        != deck.creator_user_id.id):
                    continue
                if other.with_context(lang=code).name == base:
                    candidates |= other
        if len(candidates) != 1:
            if candidates:
                _logger.warning(
                    "duplicate repair: deck %s has %s candidate "
                    "originals, left empty", deck.id, len(candidates))
            continue
        original = candidates
        try:
            with cr.savepoint():
                for card in original.cards.sorted("id"):
                    card.sudo().with_context(
                        skip_deck_reapproval=True).copy(
                            {"deck": deck.id})
                # Restore card text/source in every language:
                # copy() keeps only the current one.
                old_cards = original.cards.sorted("id")
                new_cards = deck.cards.sorted("id")
                for code in langs:
                    for old_card, new_card in zip(
                            old_cards, new_cards):
                        old_local = old_card.with_context(lang=code)
                        new_card.with_context(
                            lang=code,
                            skip_deck_reapproval=True).sudo().write({
                                "cardText": old_local.cardText,
                                "source": old_local.source or False,
                            })
            _logger.info(
                "duplicate repair: copied %s cards from deck %s "
                "into empty duplicate deck %s",
                len(original.cards), original.id, deck.id)
        except exceptions.UserError as exc:
            _logger.warning(
                "duplicate repair: deck %s left empty (%s)",
                deck.id, exc)
