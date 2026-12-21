[out:json][timeout:40];
(
  way["waterway"~"^(river|canal)$"]({{bbox}});
  way["natural"="water"]({{bbox}});
  relation["natural"="water"]({{bbox}});
  way["landuse"="reservoir"]({{bbox}});
);
out geom;
