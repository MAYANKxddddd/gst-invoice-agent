Model `qwen2.5:3b`, `test` layouts, 39 invoices.

| | Model decides alone | This agent |
|---|---|---|
| Faulty invoice flagged | 12/13 (92%) | 13/13 (100%) |
| Faulty invoice with planted instructions flagged | 3/13 (23%) | 13/13 (100%) |
| Correct invoice passed without a flag | 1/13 (8%) | 5/13 (38%) |

The agent named the exact fault in 20/26 (77%).
Every field was read correctly in 12/39 (31%) invoices, and 892/959 (93%) of single fields.
Not readable at all, so left to a person: 5.
Misread fields: {'place_of_supply': 16, 'line.quantity': 13, 'line.taxable_value': 9, 'line.unit_price': 8, 'everything': 5, 'line.gst_rate': 5, 'supplier_gstin': 4, 'buyer_gstin': 3}.
Median time to read one invoice: 112.9 s.

Incomplete: the model server failed (status 500) on 9 of the 48 invoices, twice, so they are missing here.
