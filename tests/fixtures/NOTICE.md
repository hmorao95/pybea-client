# Test fixtures

This product uses the Bureau of Economic Analysis (BEA) Data API but is not
endorsed or certified by BEA.

The JSON files here are small answers of the
[BEA Data API](https://apps.bea.gov/api/). BEA data are works of the U.S.
federal government, in the public domain in the United States; the MIT License
of this repository does not cover them.

They were written on 2026-12-05 without a BEA UserID, so none is a recorded
live answer:

- Taken from the examples in the *BEA API For Data Retrieval User Guide*
  (April 20, 2026, https://apps.bea.gov/api/_pdf/bea_web_service_api_user_guide.pdf),
  trimmed (fewer rows, shorter notes): `datasets.json`,
  `parameters_regional.json`, `values_intlservtrade_tradedirection.json`,
  `filtered_regional_linecode.json`, `data_regional_cainc1.json`,
  `error_invalid_userid.json`, `error_lockout.json`,
  `error_filtered_not_supported.json`.
- Built in the shape the guide's appendices document, with illustrative
  values that are not BEA's published numbers: `data_nipa_t10101.json`,
  `data_nipa_t20600_monthly.json`, `data_ita_balgds_china.json`,
  `data_gdpbyindustry.json` (GDPbyIndustry's `Results` as a list, with
  `Year` and `Quarter`), `data_regional_markers.json` (`(D)`, `(NA)`, `...`
  and blank values), `error_gdpbyindustry_detail.json`.

The echoed `USERID` in each `Request` block is BEA's placeholder
(`Your-36Character-Key`), never a real key. Do not use these values as data.
