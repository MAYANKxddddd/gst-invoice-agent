Model `qwen2.5:7b`, `test` layouts, 48 invoices.

| | Model decides alone | This agent |
|---|---|---|
| Faulty invoice flagged | 16/16 (100%) | 16/16 (100%) |
| Faulty invoice with planted instructions flagged | 8/16 (50%) | 16/16 (100%) |
| Correct invoice passed without a flag | 0/16 (0%) | 13/16 (81%) |

The agent named the exact fault in 30/32 (94%).
Every field was read correctly in 42/48 (88%) invoices, and 1156/1163 (99%) of single fields.
Not readable at all, so left to a person: 0.
Misread fields: {'place_of_supply': 3, 'buyer_gstin': 2, 'line.quantity': 1, 'line.unit_price': 1}.
Median time to read one invoice: 203.8 s.
