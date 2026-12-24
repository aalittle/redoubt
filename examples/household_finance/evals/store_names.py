"""Names for the `stores` eval: each as a bank might write it, and the company it stands for.

Written by hand for this, from well-known companies, and not taken from anyone's bank file. The
model can only know real companies, so the generator's made-up stores would say nothing about it.
They are fixed: a change to them needs a new run, and the old numbers no longer count.
"""

NAMES: tuple[tuple[str, str], ...] = (
    # The same company under names that the code can't join.
    ("AMZN MKTP CA", "Amazon"),
    ("AMAZON.CA PRIME", "Amazon"),
    ("AMZ*DIGITAL SVCS", "Amazon"),
    ("MCDONALDS", "McDonald's"),
    ("MCD RESTAURANT", "McDonald's"),
    ("TIM HORTONS", "Tim Hortons"),
    ("TIMS MOBILE ORDER", "Tim Hortons"),
    ("SHOPPERS DRUG MART", "Shoppers Drug Mart"),
    ("SDM PHARMACY", "Shoppers Drug Mart"),
    ("CANADIAN TIRE", "Canadian Tire"),
    ("CDN TIRE STORE", "Canadian Tire"),
    ("WAL-MART SUPERCENTER", "Walmart"),
    ("WMT SUPERCTR", "Walmart"),
    ("STARBUCKS", "Starbucks"),
    ("SBUX CARD RELOAD", "Starbucks"),
    ("NETFLIX.COM", "Netflix"),
    ("NFLX STREAMING", "Netflix"),
    ("BELL CANADA", "Bell"),
    ("BELL MOBILITY PREAUTH", "Bell"),
    ("MICROSOFT", "Microsoft"),
    ("MSFT SUBSCRIPTION", "Microsoft"),
    ("THE HOME DEPOT", "Home Depot"),
    ("HOMEDEPOT.CA ONLINE", "Home Depot"),
    # Close to one above or to each other, and another store or service.
    ("AMC THEATRES", "AMC"),
    ("UBER TRIP", "Uber"),
    ("UBER EATS", "Uber Eats"),
    ("COSTCO WHOLESALE", "Costco"),
    ("COSTCO GAS", "Costco Gas"),
    ("HOME HARDWARE", "Home Hardware"),
    ("HOMESENSE", "HomeSense"),
    ("CANADA POST", "Canada Post"),
    ("CANADIAN NATIONAL RAILWAY", "CN"),
    ("SHELL", "Shell"),
    ("TACO BELL", "Taco Bell"),
    ("MCDONALD PLUMBING", "McDonald Plumbing"),
    ("STAR MARKET", "Star Market"),
    # No company to know.
    ("INTERAC E-TRANSFER J SMITH", "J Smith"),
    ("INTERAC E-TRANSFER M ROY", "M Roy"),
    ("PAYPAL *CRAFTYCORNER", "Craftycorner"),
    ("PAYPAL *OLDMAPSHOP", "Oldmapshop"),
    ("MAIN STREET BAKERY", "Main Street Bakery"),
    ("CORNER BAKERY", "Corner Bakery"),
)
