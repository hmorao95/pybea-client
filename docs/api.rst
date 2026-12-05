API reference
=============

Client
------

.. autoclass:: pybea.BEA
   :members:
   :show-inheritance:

.. autoexception:: pybea.BEAError

.. autoexception:: pybea.QuotaExhausted

Limits
------

.. data:: pybea.BEA_LIMIT

   The request limit, 100 requests a minute per UserID (a wrapkit
   ``RateLimit``; ``pybea.RATE_LIMIT`` is the same object). Source: BEA API
   For Data Retrieval User Guide, April 20, 2026, pages 4-5.

.. data:: pybea.MAX_BYTES_PER_MINUTE

   100 MB (counted as 10^8 bytes) of data per UserID in any 60 seconds.

.. data:: pybea.MAX_ERRORS_PER_MINUTE

   30 errors per UserID in any 60 seconds.

Constants
---------

.. data:: pybea.BASE_URL

   The one endpoint, ``https://apps.bea.gov/api/data``.

.. data:: pybea.DATASETS

   The datasets the API offers, spelled as BEA spells them.

.. data:: pybea.NOTICE

   The notice BEA's API terms of service ask applications to display.

Command line
------------

.. autofunction:: pybea.main
