"""Hypothesis strategies for what the app is given: phone numbers, texts and names."""

import string
from io import BytesIO

from hypothesis import strategies as st
from PIL import Image

DIGITS = string.digits
AREA_CODES = ("212", "281", "305", "713", "832")
# {country: (what comes before the digits that vary, how many vary)} for numbers valid whatever those digits are
ABROAD = {"BR": ("+55119", 8), "GB": ("+447400", 6), "MX": ("+52551", 7)}
US_FORMATS = (
	"({0}) {1}-{2}",
	"{0}-{1}-{2}",
	"{0}.{1}.{2}",
	"{0}{1}{2}",
	"1 {0} {1} {2}",
	"+1{0}{1}{2}",
	" +1 ({0}) {1} {2} ",
)


def digits(count: int) -> st.SearchStrategy[str]:
	return st.text(DIGITS, min_size=count, max_size=count)


us_parts = st.tuples(
	st.sampled_from(AREA_CODES), st.builds("{}{}".format, st.sampled_from(DIGITS[2:]), digits(2)), digits(4)
)
us_numbers = us_parts.map(lambda parts: "+1" + "".join(parts))
numbers_abroad = st.sampled_from(sorted(ABROAD.values())).flatmap(
	lambda kind: digits(kind[1]).map(lambda end: kind[0] + end)
)
numbers = us_numbers | numbers_abroad
# (E.164, the same number as a person types it)
typed_us_numbers = st.builds(
	lambda parts, form: ("+1" + "".join(parts), form.format(*parts)), us_parts, st.sampled_from(US_FORMATS)
)
# Too short, too long, an area code that starts with 0, or no number at all.
not_numbers = st.one_of(
	digits(5),
	digits(18).map(lambda end: f"+1{end}"),
	digits(9).map(lambda end: f"+10{end}"),
	st.text(string.ascii_letters, min_size=1, max_size=12),
)


def two_numbers(source=numbers) -> st.SearchStrategy[list[str]]:
	return st.lists(source, min_size=2, max_size=2, unique=True)


# Letters, accents, symbols and an emoji. Frappe removes HTML tags from what it saves, so < and > are left out.
# Never empty or only spaces.
CHARACTERS = "abcXYZ 09éñç'\"&/,.-!?👍"
messages = st.builds("{}{}".format, st.text(CHARACTERS, max_size=40), st.sampled_from("aZ9é"))
names = st.builds("{}{}".format, st.sampled_from("ABÉ"), st.text("abcé'- ", max_size=10)).map(str.strip)
ids = st.text(string.ascii_lowercase + DIGITS, min_size=20, max_size=20)
sids = st.text("0123456789abcdef", min_size=32, max_size=32)
emails = ids.map(lambda name: f"{name}@example.com")


def images(content_type: str) -> st.SearchStrategy[bytes]:
	"""Pictures that open, of any size up to 9 by 9 and any gray."""

	def draw(size: tuple[int, int], gray: int) -> bytes:
		file = BytesIO()
		Image.new("L", size, gray).save(file, content_type.removeprefix("image/").upper())
		return file.getvalue()

	return st.builds(draw, st.tuples(st.integers(1, 9), st.integers(1, 9)), st.integers(0, 255))
