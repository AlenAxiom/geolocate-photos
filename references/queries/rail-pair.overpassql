[out:json][timeout:40];
way["waterway"="river"]({{bbox}})->.rivers;
way(around.rivers:0)["railway"="rail"]["bridge"]["bridge"!="no"]({{bbox}})->.rail;
// 附近另有一条不同 ID 的跨河铁路 way。仍需按桥墩和线位排除同桥拆段。
foreach.rail->.one(
  way.rail(around.one:200)->.nearby;
  (.nearby; - .one;);
  out geom;
);
