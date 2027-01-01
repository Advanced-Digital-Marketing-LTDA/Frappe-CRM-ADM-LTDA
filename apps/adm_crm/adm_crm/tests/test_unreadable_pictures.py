from collections import Counter

import frappe
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.tests.generators import images
from adm_crm.tests.gohighlevel import FILES, Location, contacts, plain, texts
from adm_crm.tests.screen import ScreenCase
from adm_crm.tests.site import on_site

# What a picture's address can give: the picture, or bytes that only its name calls a picture.
downloads = st.lists(
	st.tuples(st.booleans(), images("image/jpeg"), st.binary(min_size=1, max_size=20)), min_size=1, max_size=3
)


class TestUnreadablePictures(ScreenCase):
	# rule: R-screen-15
	@on_site
	@given(contacts("contact", name=plain), texts("text", "contact"), downloads)
	def test_a_picture_that_cannot_be_opened_is_listed_and_the_rest_moves(self, contact, text, downloads):
		urls = [f"https://{FILES}/{number}/image.jpg" for number in range(len(downloads))]
		sent = {
			url: picture if opens else junk
			for url, (opens, picture, junk) in zip(urls, downloads, strict=True)
		}
		shown = self.run_import(Location([contact], texts=[{**text, "attachments": urls}], files=sent))
		self.assertEqual(shown.status, "Finished")
		saved = frappe.db.get_value("SMS Message", {"external_id": "text"})
		attached = frappe.get_all("File", {"attached_to_name": saved}, pluck="file_name")
		opened = [number for number, (opens, _, _) in enumerate(downloads, 1) if opens]
		self.assertEqual(Counter(int(name.split("-")[1]) for name in attached), Counter(opened))
		listed = [line for line in shown.report.splitlines() if "Picture " in line]
		self.assertEqual(len(listed), len(downloads) - len(opened))
