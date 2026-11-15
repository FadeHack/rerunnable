import csv
import io
from urllib.request import urlopen

from net_download import mean

URL = "https://zenodo.org/records/1234567/files/data.csv"

with urlopen(URL, timeout=30) as r:
    text = r.read().decode()
xs = [float(row["x"]) for row in csv.DictReader(io.StringIO(text))]
print(mean(xs))
