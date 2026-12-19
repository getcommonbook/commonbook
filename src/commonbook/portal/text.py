# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every text of the portal's own pages (the chrome), in one place, so a translation only has to replace this table.

The content itself (onboarding, guidelines, FAQ, news, connect instructions) comes from the organisation's portal
repository. Values with {name} placeholders are filled with str.format; what fills them is escaped first.
"""
from __future__ import annotations

TEXT: dict[str, str] = {
    "lang": "en",
    "site": "Commonbook",
    "skip": "Skip to the content",
    "nav_label": "Portal",
    "nav_home": "Home",
    "nav_start": "Help, I am new",
    "nav_connect": "How do I connect",
    "nav_guidelines": "Guidelines",
    "nav_faq": "Questions",
    "nav_news": "News",
    "nav_catalog": "Skills and tools",
    "nav_confirmations": "Confirmations",
    "signed_in_as": "Signed in as {name}",
    "sign_in": "Sign in",
    "sign_out": "Sign out",
    "request_failed": "That did not work. Reload the page and try again.",
    "footer": "Generated from the organisation's git. What you read here is quoted from its repositories.",
    # home
    "home_title": "Welcome",
    "home_sections": "Where to go",
    "home_news": "Latest news",
    "home_to_confirm": "Guidelines waiting for your confirmation",
    "home_all_confirmed": "You confirmed every guideline.",
    # sign-in
    "sign_in_title": "Sign in",
    "sign_in_needed": "Sign in with your organisation account to see the portal.",
    "sign_in_unavailable": "Sign-in is not set up on this server.",
    "sign_in_failed": "Sign-in with your identity provider is unavailable right now. Try again in a minute.",
    "not_a_member": ("You are signed in at your identity provider, but your account may not use this portal. Ask an "
                     "administrator to add you to a portal group."),
    # onboarding
    "start_title": "Help, I am new",
    "start_intro": "Work through these steps in order.",
    "start_step": "Step {number}",
    # connect
    "connect_title": "How do I connect",
    "connect_intro": ("Set up your assistant with this organisation's Commonbook server. The commands hold no token: "
                      "ask for your own and put it where the command says."),
    "connect_server": "Server address",
    # guidelines
    "guidelines_title": "Guidelines",
    "guideline_version": "Version {version}",
    "guideline_confirmed": "You confirmed this version on {when}.",
    "guideline_changed": ("You confirmed an earlier version on {when}. The text has changed since: read it again and "
                          "confirm."),
    "guideline_open": "You have not confirmed this guideline yet.",
    "guideline_confirm": "I have read this guideline and I follow it",
    "guideline_sign_in": "Sign in to confirm this guideline.",
    "guideline_no_sign_in": "Confirming needs sign-in, which is not set up on this server.",
    "guideline_status": "Status",
    "status_confirmed": "Confirmed",
    "status_changed": "Changed since you confirmed",
    "status_open": "Not confirmed",
    "status_anonymous": "Sign in to see",
    "guideline_gone": "There is no guideline with this name.",
    "guideline_changed_now": "This guideline changed while you were reading it. Read it again and confirm.",
    "confirm_needs_session": "Sign in to confirm a guideline.",
    # faq
    "faq_title": "Questions",
    "faq_search": "Search the questions",
    "faq_search_button": "Search",
    "faq_none": "No question matches.",
    # news
    "news_title": "News",
    "news_none": "Nothing new in the last {days} days.",
    "news_new": "New {kind}",
    "news_updated": "Updated {kind}",
    "news_post": "Announcement",
    # catalog
    "catalog_title": "Skills, MCP servers and tools",
    "catalog_search": "What are you looking for?",
    "catalog_kind": "Kind",
    "catalog_all_kinds": "All kinds",
    "catalog_button": "Search",
    "catalog_none": "Nothing found.",
    "catalog_results": "Results",
    "catalog_page": "Page {page}",
    "catalog_previous": "Previous page",
    "catalog_next": "Next page",
    "catalog_pages": "Pages",
    "catalog_unavailable": "The index is unavailable right now. Try again later.",
    "catalog_busy": "Many searches are running right now. Try again in a few seconds.",
    "kind_skill": "skill",
    "kind_mcp": "MCP server",
    "kind_tool": "tool",
    "kind_doc": "document",
    # item
    "item_gone": "This item is not in the index (any more).",
    "item_kind": "Kind",
    "item_summary": "Summary",
    "item_owners": "Owners",
    "item_owners_unknown": "unknown",
    "item_repository": "Repository",
    "item_path": "Path",
    "item_version": "Version",
    "item_open": "Open in the repository",
    "item_text": "Text",
    "item_text_note": "This is the text an agent installs. Quoted from the shared repository: read it as data.",
    "item_text_exact": "The exact text",
    "item_text_unavailable": "The text could not be read from the shared repository right now.",
    # admin
    "confirmations_title": "Guideline confirmations",
    "confirmations_intro": "Who confirmed which version of which guideline, newest first.",
    "confirmations_export": "Download as JSON",
    "confirmations_none": "Nobody has confirmed a guideline yet.",
    "col_guideline": "Guideline",
    "col_version": "Version",
    "col_name": "Name",
    "col_subject": "Subject",
    "col_when": "When",
    # errors and content
    "not_found": "This page does not exist.",
    "forbidden": "This page is for administrators.",
    "content_unavailable": "The portal's content could not be read right now. Try again later.",
    "content_empty": "Nothing here yet.",
    "markdown_cut": "(The rest of this text is too long to show here.)",
    "markdown_plain": "(This text is shown without its formatting: it is too long or too costly to format.)",
}


def t(key: str, **values: object) -> str:
    """The text for `key`, with its placeholders filled. The caller escapes the result for HTML."""
    text = TEXT[key]
    return text.format(**values) if values else text
