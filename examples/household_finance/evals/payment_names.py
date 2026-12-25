"""Names for the `payments` eval: each as a bank might write it, and what the payment is for.

Written by hand for this, from well-known companies, and not taken from anyone's bank file. None
means that no kind in the list fits, so that a guess is wrong. They are fixed: a change to them
needs a new run, and the old numbers no longer count.
"""

NAMES: tuple[tuple[str, str | None], ...] = (
    ("NETFLIX.COM", "Video"),
    ("DISNEY PLUS", "Video"),
    ("CRAVE TORONTO", "Video"),
    ("SPOTIFY P1A2B3", "Music"),
    ("TIDAL MUSIC", "Music"),
    ("NYTIMES DIGITAL", "News and reading"),
    ("AUDIBLE CA", "News and reading"),
    ("PLAYSTATION PLUS", "Games"),
    ("XBOX GAME PASS", "Games"),
    ("DROPBOX", "Cloud storage"),
    ("GOOGLE ONE", "Cloud storage"),
    ("ADOBE CREATIVE CLD", "Software"),
    ("MICROSOFT 365", "Software"),
    ("COSTCO MEMBERSHIP", "Shopping membership"),
    ("AMAZON PRIME MEMBER", "Shopping membership"),
    ("DOORDASH DASHPASS", "Food delivery"),
    ("HELLOFRESH", "Food delivery"),
    ("GOODLIFE FITNESS", "Gym and fitness"),
    ("PELOTON MEMBERSHIP", "Gym and fitness"),
    ("ROGERS WIRELESS", "Mobile phone"),
    ("KOODO MOBILE", "Mobile phone"),
    ("TEKSAVVY SOLUTIONS", "Internet"),
    ("ENBRIDGE GAS", "Power, heat and water"),
    ("NOVA SCOTIA POWER", "Power, heat and water"),
    ("ADT SECURITY", "Home security"),
    ("TINDER GOLD", "Dating"),
    ("DUOLINGO PLUS", "Education"),
    ("UNICEF CANADA", "Donation"),
    ("GREAT CLIPS", None),
    ("CITY PARKING PERMIT", None),
)
