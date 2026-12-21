[out:json][timeout:40];
way["railway"="rail"]["highspeed"="yes"]["bridge"]["bridge"!="no"]({{bbox}})->.rail;
way(around.rail:0)["highway"="motorway"]({{bbox}})->.roads;
way(around.rail:200)(around.roads:200)["highway"="motorway"]["bridge"]["bridge"!="no"]({{bbox}})->.bridges;
// 候选线段。精确到交点附近 200 m 的筛选由 overpass.py 在本地完成。
(.rail;.roads;.bridges;);
out geom;
