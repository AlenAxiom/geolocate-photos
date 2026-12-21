[out:json][timeout:40];
nwr["leisure"="marina"]({{bbox}})->.ports;
nwr(around.ports:1500)["natural"="beach"];
out geom;
