from . import feed
from . import user_feed
import os
from dotenv import load_dotenv

load_dotenv()

# Exact feed URI from the client request
MYFEEDBUILDER_FEED_URI = os.getenv("FEED_URI") or "at://did:plc:jfw3qnnuwdqolwk3kxrfbkpq/app.bsky.feed.generator/myfeedbuilder"

algos = {
    feed.uri: feed.handler,
    user_feed.uri: user_feed.handler,
    MYFEEDBUILDER_FEED_URI: user_feed.handler  # Map the exact feed URI to the user feed handler
}
