"""Stands in for the internet: every request that `requests` would send is answered by a function instead."""

import json
import time
from contextlib import contextmanager
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import requests
from requests.adapters import HTTPAdapter
from werkzeug.wrappers import Request


class Sent:
	"""A request that the app sent."""

	def __init__(self, request: requests.PreparedRequest):
		self.request = request
		self.method, self.headers = request.method, request.headers
		url = urlsplit(request.url)
		self.host, self.path, self.query = url.netloc, url.path, dict(parse_qsl(url.query))
		self.url = request.url

	@property
	def json(self) -> dict:
		return json.loads(self.request.body)

	@property
	def form(self) -> list[tuple[str, str]]:
		return parse_qsl(self.request.body, keep_blank_values=True)

	@property
	def upload(self) -> Request:
		"""A form with files, read as a web server reads it."""
		return Request.from_values(method="POST", data=self.request.body, headers=dict(self.headers))


@contextmanager
def internet(answer):
	"""Patches what sends requests. `answer` gets each one and returns (status, body) or (status, body, headers).

	Waiting is an error, as only a busy service is waited for."""

	def send(_adapter, request, **_options):
		status, body, *headers = answer(Sent(request))
		response = requests.Response()
		response.status_code, response.url, response.request = status, request.url, request
		response.headers.update(*headers)
		response.raw = BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
		return response

	with (
		patch.object(HTTPAdapter, "send", send),
		patch.object(time, "sleep", side_effect=AssertionError("Waited for a service that is not busy")),
	):
		yield
