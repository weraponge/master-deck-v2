from mangum import Mangum

from masterdeck.cloud_server import app

handler = Mangum(app, lifespan="off")
