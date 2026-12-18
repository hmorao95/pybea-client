API reference
=============

Every name below is also importable from :mod:`pybea` itself
(``from pybea import BEA``).

Client (``pybea.client``)
-------------------------

.. autoclass:: pybea.client.BEA
   :members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, default_rate, throttle_key, retry_policy,
      logger, error_class, key_env, key_params, key_header, key_required,
      missing_key_message, response_encoding, default_cache_ttl,
      force_user_agent, announce_each_attempt, default_connect_timeout

Errors (``pybea.exceptions``)
-----------------------------

.. autoexception:: pybea.exceptions.BEAError

.. autoexception:: pybea.exceptions.QuotaExhausted

Limits
------

.. data:: pybea.client.BEA_LIMIT

   The request limit, 100 requests a minute per UserID (a wrapkit
   ``RateLimit``; ``pybea.RATE_LIMIT`` is the same object). Source: BEA API
   For Data Retrieval User Guide, April 20, 2026, pages 4-5.

.. data:: pybea.client.MAX_BYTES_PER_MINUTE

   100 MB (counted as 10^8 bytes) of data per UserID in any 60 seconds.

.. data:: pybea.client.MAX_ERRORS_PER_MINUTE

   30 errors per UserID in any 60 seconds.

Constants
---------

.. data:: pybea.client.BASE_URL

   The one endpoint, ``https://apps.bea.gov/api/data``.

.. data:: pybea.query.DATASETS

   The datasets the API offers, spelled as BEA spells them.

.. data:: pybea.client.NOTICE

   The notice BEA's API terms of service ask applications to display.

Helper modules
--------------

These modules hold the client's pure helpers (no HTTP); their functions are
private.

.. automodule:: pybea.query

.. automodule:: pybea.parsing

.. automodule:: pybea.frames

Command line (``pybea.cli``)
----------------------------

.. autofunction:: pybea.cli.cli

.. autofunction:: pybea.cli.main
