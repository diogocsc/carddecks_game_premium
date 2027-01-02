# -*- coding: utf-8 -*-
import base64

from odoo import fields, http
from odoo.http import request
from odoo.exceptions import AccessError, UserError


class PremiumDecksController(http.Controller):
    def _is_admin(self):
        return request.env.user.has_group("base.group_system")

    def _is_premium(self):
        return self._is_admin() or request.env[
            "user.subscription"].sudo().user_has_premium_access(
                request.env.user.id)

    def _deck_limit_values(self):
        Deck = request.env["carddecks.deck"].sudo()
        return {
            "is_premium": self._is_premium(),
            "can_create": Deck.can_user_create_deck(request.env.user),
            "free_deck_limit": Deck.free_deck_limit(),
            "free_card_limit": Deck.free_card_limit(),
            "created_deck_count": Deck.user_created_deck_count(request.env.user),
        }

    def _listing_values(self, post, deck=None):
        """Free: only Listed (Free)/Unlisted, driving is_public.

        Premium/admin keep every listing status. A tampered Free
        value is passed through so the model rejects it.
        """
        listing = post.get("listing_status") or (
            deck.listing_status if deck else "unlisted")
        if self._is_premium():
            return listing, bool(post.get("is_public"))
        if listing == "private":
            listing = "unlisted"
        return listing, listing == "listed_free"

    def _website_languages(self):
        """Languages installed on this website (all active if none)."""
        langs = request.website.sudo().language_ids.filtered("active") \
            if getattr(request, "website", None) else None
        if not langs:
            langs = request.env["res.lang"].sudo().search(
                [("active", "=", True)], order="id")
        return langs

    def _selected_language_ids(self):
        """(ids, error): checked deck languages, at least one."""
        allowed = self._website_languages()
        raw = request.httprequest.form.getlist("language_ids")
        ids = []
        for value in raw:
            try:
                lang_id = int(value)
            except (TypeError, ValueError):
                continue
            if lang_id in allowed.ids and lang_id not in ids:
                ids.append(lang_id)
        if ids:
            return ids, None
        if (request.context.get("lang") or "").startswith("en"):
            return [], ("Select at least one language for this deck. "
                        "Nothing was saved.")
        return [], ("Seleciona pelo menos uma língua para este "
                    "baralho. Nada foi guardado.")

    def _card_lines(self, post):
        return [line.strip() for line in
                (post.get("cards_text") or "").splitlines() if line.strip()]

    def _card_limit_error(self, current, adding):
        """PT/EN message when a Free deck would exceed the card limit."""
        if self._is_premium():
            return None
        limit = request.env["carddecks.deck"].sudo().free_card_limit()
        if current + adding <= limit:
            return None
        remaining = max(0, limit - current)
        if (request.context.get("lang") or "").startswith("en"):
            return ("Free plan limit: a deck can have up to %s cards. "
                    "This deck already has %s card(s), so you can add "
                    "%s more. Nothing was saved. Upgrade to Premium "
                    "for unlimited cards." % (limit, current, remaining))
        return ("Limite do plano Free: um baralho pode ter até %s "
                "cartas. Este baralho já tem %s carta(s), por isso só "
                "podes adicionar mais %s. Nada foi guardado. Faz "
                "upgrade para Premium para cartas sem limite."
                % (limit, current, remaining))

    def _uploaded_image(self, field_name):
        """Server-side cover/card upload from the editor form.

        The file field travels with Save (multipart), so the image
        is committed to GitHub, registered in the DB and written
        to the deck/card even when the editor JS upload never ran
        or failed (staging deck 132 cover). When the JS upload
        already succeeded it clears the file input, so this does
        not duplicate it. Returns (values, error): values is {}
        when no file was sent, else {'url':..., 'image':...}.
        """
        upload = request.httprequest.files.get(field_name)
        if not upload or not upload.filename:
            return {}, None
        data = upload.read()
        lang_en = (request.context.get("lang") or "").startswith("en")
        try:
            record = request.env["carddecks.image.upload"].sudo() \
                .register_upload(upload.filename, data,
                                 user=request.env.user,
                                 lang_en=lang_en)
        except UserError as exc:
            return {}, str(exc)
        return {"url": record.url,
                "image": base64.b64encode(data)}, None

    def _render_editor(self, mode, deck=None, error=None,
                       upload_error=None):
        categories = request.env["carddecks.category"].sudo().search([])
        card_count = len(deck.cards) if deck else 0
        limit = request.env["carddecks.deck"].sudo().free_card_limit()
        languages = self._website_languages()
        if deck:
            selected = [lang.id for lang in deck.available_languages()
                        if lang.id in languages.ids] or languages.ids
            suggested = deck.suggested_language_codes()
        else:
            selected = languages.ids
            suggested = []
        return request.render(
            "carddecks_game_premium.deck_edit_page",
            {"mode": mode, "deck": deck, "categories": categories,
             # NOT "languages": website.layout injects its own
             # "languages" (list of (code, name) tuples for the
             # language selector), which overwrote this recordset
             # and made the editor 500 on lang.id.
             "deck_languages": languages,
             "selected_language_ids": selected,
             "suggested_language_codes": suggested,
             "user": request.env.user, "card_count": card_count,
             "cards_remaining": max(0, limit - card_count),
             "card_limit_error": error,
             "upload_error": upload_error,
             **self._deck_limit_values()})

    def _get_owned_deck(self, deck_id, allow_admin=False):
        deck = request.env["carddecks.deck"].sudo().browse(int(deck_id))
        if not deck.exists():
            return None
        if deck.creator_user_id.id != request.env.user.id and not (
                allow_admin and self._is_admin()):
            raise AccessError("Not your deck")
        return deck

    def _get_owned_card(self, deck, card_id):
        card = request.env["carddecks.card"].sudo().browse(int(card_id))
        if not card.exists():
            return None
        if not card.deck or card.deck.id != deck.id:
            raise AccessError("Card not in this deck")
        return card

    @http.route("/my/decks", type="http", auth="user", website=True)
    def my_decks(self, **kwargs):
        user = request.env.user
        limit_values = self._deck_limit_values()
        is_premium = limit_values["is_premium"]
        decks = request.env["carddecks.deck"].sudo().search(
            [("creator_user_id", "=", user.id)],
            order="creation_date desc, id desc",
        )
        purchased_decks = request.env["carddecks.deck"].sudo().browse()
        Entitlement = request.env.get("carddecks_marketplace.entitlement")
        if Entitlement is not None:
            entitlements = Entitlement.sudo().search(
                [("user_id", "=", user.id), ("active", "=", True)],
                order="create_date desc, id desc",
            )
            purchased_decks = entitlements.mapped("deck_id").filtered(
                lambda deck: deck.exists() and deck.id not in decks.ids)
        played_decks = request.env["carddecks.deck"].sudo().browse()
        History = request.env.get("carddecks.deck.play.history")
        if History is not None:
            histories = History.sudo().search(
                [("user_id", "=", user.id)],
                order="last_played_date desc, id desc",
            )
            seen_ids = set(decks.ids) | set(purchased_decks.ids)
            played_ids = []
            for history in histories:
                deck = history.deck_id
                if deck.exists() and deck.id not in seen_ids:
                    seen_ids.add(deck.id)
                    played_ids.append(deck.id)
            if played_ids:
                played_decks = request.env["carddecks.deck"].sudo().browse(played_ids)
        return request.render(
            "carddecks_game_premium.my_decks_page",
            {"decks": decks, "purchased_decks": purchased_decks,
             "played_decks": played_decks, **limit_values,
             "user": user,
             "delete_blocked": bool(kwargs.get("delete_blocked"))},
        )

    @http.route("/my/deck/new", type="http", auth="user", website=True, methods=["GET", "POST"])
    def deck_new(self, **post):
        user = request.env.user
        limit_values = self._deck_limit_values()
        if not limit_values["can_create"]:
            return request.render(
                "carddecks_game_premium.premium_required_page",
                {**limit_values, "limit_reached": True})

        if request.httprequest.method == "GET":
            return self._render_editor("create")

        error = self._card_limit_error(0, len(self._card_lines(post)))
        if error:
            return self._render_editor("create", error=error)

        language_ids, language_error = self._selected_language_ids()
        if language_error:
            return self._render_editor(
                "create", upload_error=language_error)

        cover_vals, upload_error = self._uploaded_image("cover_file")
        if upload_error:
            return self._render_editor(
                "create", upload_error=upload_error)

        listing_status, is_public = self._listing_values(post)
        values = {
            "name": (post.get("name") or "").strip(),
            "description": (post.get("description") or "").strip(),
            "category": int(post.get("category")) if post.get("category") else False,
            "url": (post.get("url") or "").strip() or False,
            "creator_user_id": user.id,
            "is_user_created": True,
            "is_public": is_public,
            "approval_status": "draft" if is_public else "approved",
            "listing_status": listing_status,
            "sale_price": float(post.get("sale_price") or 0.0),
            "language_ids": [(6, 0, language_ids)],
        }
        values.update(cover_vals)

        deck = request.env["carddecks.deck"].sudo().create(values)

        # Optional: create cards from textarea (one per line)
        lines = self._card_lines(post)
        if lines:
            Card = request.env["carddecks.card"].sudo()
            Card.create([{"cardText": text, "deck": deck.id}
                         for text in lines])

        return request.redirect("/my/decks")

    @http.route("/my/deck/<int:deck_id>/edit", type="http", auth="user", website=True, methods=["GET", "POST"])
    def deck_edit(self, deck_id, **post):
        deck = self._get_owned_deck(deck_id, allow_admin=True)
        if not deck:
            return request.not_found()

        if request.httprequest.method == "GET":
            return self._render_editor("edit", deck=deck)

        # Validate before saving anything: an over-limit batch must
        # not leave metadata saved with the cards silently dropped.
        error = self._card_limit_error(
            len(deck.cards), len(self._card_lines(post)))
        if error:
            return self._render_editor("edit", deck=deck, error=error)

        language_ids, language_error = self._selected_language_ids()
        if language_error:
            return self._render_editor(
                "edit", deck=deck, upload_error=language_error)

        cover_vals, upload_error = self._uploaded_image("cover_file")
        if upload_error:
            return self._render_editor(
                "edit", deck=deck, upload_error=upload_error)

        listing_status, is_public = self._listing_values(post, deck=deck)
        write_vals = {
            "name": (post.get("name") or "").strip(),
            "description": (post.get("description") or "").strip(),
            "category": int(post.get("category")) if post.get("category") else False,
            "url": (post.get("url") or "").strip() or False,
            "is_public": is_public,
            "listing_status": listing_status,
            "sale_price": float(post.get("sale_price") or 0.0),
            "language_ids": [(6, 0, language_ids)],
        }
        # Approval: model only starts a cycle on False -> True.
        # Coherent listing: public+approved never stays Private.
        if self._is_premium() and write_vals["is_public"] and write_vals["listing_status"] in (
                "private", "unlisted", False):
            if deck.approval_status in (False, "approved") or self._is_admin():
                write_vals["listing_status"] = (
                    "listed_premium" if deck.deck_type == "premium"
                    else "listed_free")
        if not write_vals["is_public"] and write_vals["listing_status"] in (
                "listed_free", "listed_premium"):
            write_vals["listing_status"] = (
                "private" if self._is_premium() else "unlisted")
        write_vals.update(cover_vals)
        deck.sudo().write(write_vals)

        # Add new cards (optional)
        lines = self._card_lines(post)
        if lines:
            Card = request.env["carddecks.card"].sudo()
            Card.create([{"cardText": text, "deck": deck.id}
                         for text in lines])

        if deck.creator_user_id.id != request.env.user.id:
            return request.redirect(f"/my/deck/{deck.id}/edit")
        return request.redirect("/my/decks")

    @http.route("/my/deck/<int:deck_id>/duplicate", type="http",
                auth="user", website=True, methods=["POST"])
    def deck_duplicate(self, deck_id, **post):
        """Duplicate one of the user's own decks.

        The copy is private/unlisted and not for sale or featured,
        whatever the original's state; publishing it later goes
        through the normal approval cycle. The Free deck limit is
        the configurable one (can_user_create_deck + the model
        create guard with its advisory lock), so a Free user at
        the limit cannot duplicate either.
        """
        deck = self._get_owned_deck(deck_id)
        if not deck:
            return request.not_found()
        limit_values = self._deck_limit_values()
        if not limit_values["can_create"]:
            return request.render(
                "carddecks_game_premium.premium_required_page",
                {**limit_values, "limit_reached": True})
        is_en = (request.context.get("lang") or "").startswith("en")
        is_premium = limit_values["is_premium"]
        defaults = {
            "name": "%s (%s)" % (deck.name or "",
                                 "copy" if is_en else "cópia"),
            "creator_user_id": request.env.user.id,
            "is_user_created": True,
            "is_public": False,
            "listing_status": "private" if is_premium else "unlisted",
            "approval_status": "approved",
            "rejection_reason": False,
            "is_featured": False,
            "play_count": 0,
            "last_played_date": False,
            "creation_date": fields.Datetime.now(),
        }
        if not is_premium:
            # A deck created while Premium, duplicated on Free,
            # becomes a Free deck (model rejects other types).
            defaults["deck_type"] = "free"
        # Marketplace fields live in carddecks_marketplace, which
        # this module does not depend on: reset only if present,
        # so the copy is never silently put up for sale.
        for field_name, value in (
                ("marketplace_for_sale", False),
                ("marketplace_for_sale_credits", False),
                ("marketplace_sales_count", 0),
                ("marketplace_previous_listing_status", False)):
            if field_name in deck._fields:
                defaults[field_name] = value
        try:
            # Deck.copy() does NOT copy cards: the One2many
            # `cards` field has copy=False (Odoo default), so
            # each card is copied explicitly below, pointing at
            # the new deck. Context flags: no approval
            # emails/re-approval for a private copy whose cards
            # are then re-translated below.
            new_deck = deck.sudo().with_context(
                skip_deck_approval_emails=True,
                skip_deck_reapproval=True).copy(defaults)
            for card in deck.cards.sorted("id"):
                card.sudo().with_context(
                    skip_deck_reapproval=True).copy(
                        {"deck": new_deck.id})
            self._restore_copy_translations(deck, new_deck)
        except UserError:
            # Free deck/card limit hit between check and copy:
            # nothing is kept, show the limit page.
            request.env.cr.rollback()
            return request.render(
                "carddecks_game_premium.premium_required_page",
                {**self._deck_limit_values(), "limit_reached": True})
        return request.redirect("/my/deck/%s/edit" % new_deck.id)

    def _restore_copy_translations(self, deck, new_deck):
        """copy() keeps only the current language of translated
        fields; restore name/description and card text/source in
        every website language from the original."""
        old_cards = deck.cards.sorted("id")
        new_cards = new_deck.cards.sorted("id")
        for website_lang in self._website_languages():
            code = website_lang.code
            suffix = "copy" if code.startswith("en") else "cópia"
            original = deck.with_context(lang=code)
            new_deck.with_context(
                lang=code,
                skip_deck_approval_emails=True,
                skip_deck_reapproval=True).sudo().write({
                    "name": "%s (%s)" % (original.name or "", suffix),
                    "description": original.description or False,
                })
            for old_card, new_card in zip(old_cards, new_cards):
                old_local = old_card.with_context(lang=code)
                new_card.with_context(
                    lang=code, skip_deck_reapproval=True).sudo().write({
                        "cardText": old_local.cardText,
                        "source": old_local.source or False,
                    })

    @http.route("/my/deck/<int:deck_id>/delete", type="http", auth="user", website=True, methods=["POST"])
    def deck_delete(self, deck_id, **post):
        deck = self._get_owned_deck(deck_id)
        if not deck:
            return request.not_found()
        # A bought deck cannot be deleted (marketplace guard on
        # unlink). Check BEFORE deleting cards, otherwise the cards
        # would be gone while the deck survives. Dynamic lookup:
        # this module does not depend on carddecks_marketplace.
        has_buyers = getattr(deck, "marketplace_has_buyers", None)
        if has_buyers and has_buyers():
            return request.redirect("/my/decks?delete_blocked=1")
        try:
            # Delete cards first to avoid constraint issues
            deck.cards.sudo().unlink()
            deck.sudo().unlink()
        except UserError:
            request.env.cr.rollback()
            return request.redirect("/my/decks?delete_blocked=1")
        return request.redirect("/my/decks")

    @http.route(
        "/my/deck/<int:deck_id>/card/<int:card_id>/edit",
        type="http",
        auth="user",
        website=True,
        methods=["GET", "POST"],
    )
    def card_edit(self, deck_id, card_id, **post):
        deck = self._get_owned_deck(deck_id, allow_admin=True)
        if not deck:
            return request.not_found()
        card = self._get_owned_card(deck, card_id)
        if not card:
            return request.not_found()

        if request.httprequest.method == "GET":
            categories = request.env["carddecks.category"].sudo().search([])
            return request.render(
                "carddecks_game_premium.card_edit_page",
                {"deck": deck, "card": card, "categories": categories, "user": request.env.user, "upload_error": None},
            )

        card_vals, upload_error = self._uploaded_image("card_file")
        if upload_error:
            categories = request.env["carddecks.category"].sudo().search([])
            return request.render(
                "carddecks_game_premium.card_edit_page",
                {"deck": deck, "card": card,
                 "categories": categories, "user": request.env.user,
                 "upload_error": upload_error},
            )
        write_vals = {
            "cardText": (post.get("cardText") or "").strip(),
            "url": (post.get("url") or "").strip() or False,
            "source": (post.get("source") or "").strip() or False,
            "category": int(post.get("category")) if post.get("category") else False,
            "image_has_text_below": bool(post.get("image_has_text_below")),
        }
        write_vals.update(card_vals)
        if write_vals["cardText"]:
            card.sudo().write(write_vals)
        return request.redirect(f"/my/deck/{deck.id}/edit")

    @http.route(
        "/my/deck/<int:deck_id>/card/<int:card_id>/delete",
        type="http",
        auth="user",
        website=True,
        methods=["POST"],
    )
    def card_delete(self, deck_id, card_id, **post):
        deck = self._get_owned_deck(deck_id, allow_admin=True)
        if not deck:
            return request.not_found()
        card = self._get_owned_card(deck, card_id)
        if not card:
            return request.not_found()
        card.sudo().unlink()
        return request.redirect(f"/my/deck/{deck.id}/edit")

