import tempfile
from pathlib import Path
from unittest.mock import patch

import frappe
from bs4 import BeautifulSoup
from crm.www import crm as crm_page
from frappe.utils import escape_html
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.tests.generators import messages
from adm_crm.tests.site import SiteCase, on_site
from adm_crm.www import crm

tags = st.lists(
	st.sampled_from(
		["<meta charset='utf-8'>", "<script src='/a.js'></script>", "<link rel='icon' href='/a.png'>"]
	),
	max_size=4,
)


class TestCRMPage(SiteCase):
	def page(self, html: str) -> str:
		"""The /crm page when this is the page that Frappe CRM built."""
		with tempfile.TemporaryDirectory() as folder:
			built = Path(folder, "crm.html")
			built.write_text(html, encoding="utf-8")
			with patch.object(frappe, "get_app_path", return_value=str(built)):
				return crm.get_context().adm_crm_html

	# rule: R-page-1
	@on_site
	@given(tags, messages, st.sampled_from(["", "</head>"]))
	def test_the_crm_page_is_unchanged_but_for_the_texts_tab(self, head, body, in_body):
		before, after = (
			f"<html><head>{''.join(head)}",
			f"</head><body>{escape_html(body)}{in_body}</body></html>",
		)
		page = self.page(before + after)
		self.assertTrue(page.startswith(before) and page.endswith(after))
		added = BeautifulSoup(page[len(before) : -len(after)], "html.parser").find_all(True)
		files = [tag.get("src") or tag.get("href") for tag in added]
		self.assertCountEqual([Path(file).suffix for file in files], [".js", ".css"])
		for file in files:
			app, _, path = file.removeprefix("/assets/").partition("/")
			self.assertTrue(Path(frappe.get_app_path(app, "public", *path.split("/"))).is_file())

	# rule: R-page-1
	@on_site
	@given(st.integers(0, 10**6), st.integers(0, 10**6))
	def test_the_page_is_filled_in_as_the_crm_does(self, a, b):
		page = self.page(f"<head></head>[{{{{ {a} + {b} }}}}][{{{{ boot is defined }}}}]")
		self.assertIn(f"[{a + b}][True]", page)
		# The page holds the session of who opened it.
		self.assertEqual(crm.no_cache, crm_page.no_cache)

	# rule: R-page-2
	@on_site
	@given(messages)
	def test_a_page_the_tab_cannot_be_added_to_is_an_error(self, text):
		with self.assertRaises(frappe.ValidationError):
			self.page(f"<html><body>{escape_html(text)}</body></html>")
