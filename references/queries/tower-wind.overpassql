[out:json][timeout:40];
nwr["power"="generator"]["generator:source"="wind"]({{bbox}})->.wind;
node(around.wind:5000)["power"="tower"];
out;
