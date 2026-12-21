[out:json][timeout:40];
node["power"="tower"]({{bbox}})->.pylons;
way(around.pylons:700)["railway"="rail"]["highspeed"="yes"]["bridge"]["bridge"!="no"]({{bbox}})->.viaducts;
way(around.viaducts:100)["waterway"="river"]({{bbox}});
out geom;
