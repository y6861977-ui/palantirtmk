# Masks camera credentials in go2rtc log lines. sed has no lookahead, so on a line
# without spaces this can hide more than the credentials, never less.
# URL userinfo, up to the last "@" of the word since a password may hold one
s#://[^[:space:]]*@#://*:*@#g
# credential query parameters; go2rtc prints "&" as \u0026 inside JSON
s#(([?&]|\\u0026)(user(name)?|usr|login|pass(word|wd)?|pwd|([a-z_]*_)?token|([a-z_]*_)?secret|client_private|api_?key)=)[^&[:space:]"\\]*#\1*#gI
# a URL parse error quotes the part it stopped at, which is a piece of the password
s#(invalid (port|URL escape) )[^[:space:]]+#\1*#g
