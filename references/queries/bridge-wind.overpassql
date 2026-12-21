[out:json][timeout:40];
way["bridge"]["bridge"!="no"]({{bbox}})->.bridges;
node(around.bridges:1000)["power"="generator"]["generator:source"="wind"];
out;
