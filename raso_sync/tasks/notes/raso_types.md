Status Codes
------------------------------
0 - New Data (not yet processed)
1 - Successfully imported/exported
2 - Currently being processed
3 - Error during processing
4 - Not all data processed


Export Types
------------------------------
0 - Sales
1 - Sales invoices
2 - Tara
3 - Sales returns
4 - Cash in/out
5 - Z reports
6 - Tara cash


Possible Import Types
------------------------------
0 - Shop list
1 - Partners
2 - Product groups
3 - Products
4 - Product prices
5 - Product discounts
6 - Group discounts
7 - Product prices terminated
8 - Goods weights
9 - Users
10 - Discount cards
11 - Discounted barcodes (ONLY KESKO)
12 - Agreements
13 - Authorized person
14 - Shop good attributes
15 - Unknown

0 - Parduotuvių sąrašas
1 - Klientai
2 - Prekių grupės
3 - Prekės
4 - Prekių kainos
5 - Prekių nuolaidos
6 - Grupių nuolaidos
7 - Prekių kainos terminuotos
8 - Prekių svoriai
9 - Vartotojai
10 - Nuolaidų kortelės
11 - Nukainuoti barkodai (TIK KESKO)
12 - Sutartys
13 - Įgaliotas asmuo
14 - Parduotuvės prekių atributai
15 - Nežinomas

Implemented by this app
------------------------------
1  Partners        -> Customer              (data_exports/partners.py)
2  Product groups  -> Item Group            (data_exports/good_groups.py)
3  Products        -> Item                  (data_exports/goods.py)
4  Product prices  -> Item Price            (data_exports/good_prices.py)
6  Group discounts -> RASO Group Discount   (data_exports/group_discounts.py)
9  Users           -> sent on demand from Employee (data_exports/susers.py)

5  Product discounts are not implemented yet.
