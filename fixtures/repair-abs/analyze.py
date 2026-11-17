import csv

from repair_abs import mean

with open("/home/maria/projects/repair-abs/data/input.csv") as f:
    xs = [float(row["x"]) for row in csv.DictReader(f)]
print(mean(xs))
