(function(){
  var NS="http://www.w3.org/2000/svg";
  var seed=11;
  function rnd(){seed=(seed*16807)%2147483647;return (seed-1)/2147483646}
  function el(tag,attrs,parent){var e=document.createElementNS(NS,tag);for(var k in attrs)e.setAttribute(k,attrs[k]);if(parent)parent.appendChild(e);return e}
  function hex(c){return [parseInt(c.slice(1,3),16),parseInt(c.slice(3,5),16),parseInt(c.slice(5,7),16)]}
  function mix(a,b,t){var A=hex(a),B=hex(b);return "rgb("+Math.round(A[0]+(B[0]-A[0])*t)+","+Math.round(A[1]+(B[1]-A[1])*t)+","+Math.round(A[2]+(B[2]-A[2])*t)+")"}

  function defs(svg,id){
    var d=el("defs",{},svg);
    var f=el("filter",{id:"mode-gl"+id,x:"-20%",y:"-60%",width:"140%",height:"220%"},d);
    el("feGaussianBlur",{stdDeviation:"2.2",result:"b"},f);
    var m=el("feMerge",{},f);el("feMergeNode",{in:"b"},m);el("feMergeNode",{in:"SourceGraphic"},m);
    var g2=el("filter",{id:"mode-gb"+id,x:"-30%",y:"-30%",width:"160%",height:"160%"},d);
    el("feGaussianBlur",{stdDeviation:"6"},g2);
    return d;
  }
  function wave(parent,x0,x1,cy,amp,o){
    var step=o.step||3.4,n=Math.floor((x1-x0)/step),g=el("g",{},parent);
    if(o.glow)g.setAttribute("filter","url(#mode-gl"+o.glow+")");
    for(var i=0;i<=n;i++){
      var t=i/n,x=x0+i*step;
      var e=o.env?o.env(t,i):Math.sin(Math.PI*t);
      var h=Math.max(2.2,amp*e*(o.jit===0?1:(1-(o.jit||.5)+(o.jit||.5)*rnd())));
      var l=el("line",{x1:x.toFixed(1),x2:x.toFixed(1),y1:(cy-h).toFixed(1),y2:(cy+h).toFixed(1),stroke:mix(o.c0,o.c1||o.c0,t),"stroke-width":o.w||1.5,"stroke-opacity":o.op||1,"stroke-linecap":"round","class":"bar"},g);
      l.style.animationDelay=(rnd()*.3).toFixed(2)+"s";
    }
    return g;
  }

  /* iconos centrados en 0,0 (~30px): contorno blanco limpio con algún relleno sólido, como la referencia */
  var DK="#0d0f12";
  function ln(g,tag,attrs,c,w){
    attrs.fill=attrs.fill||"none";attrs.stroke=c;attrs["stroke-width"]=w||2;attrs["stroke-linecap"]="round";attrs["stroke-linejoin"]="round";
    return el(tag,attrs,g);
  }
  /* mástil macizo + clavijero con 3 clavijas por lado (dentro de un grupo rotado) */
  function neck(r,c,len,headY){
    ln(r,"path",{d:"M0 -4V"+(-len)},c,3.6);
    ln(r,"rect",{x:-3.4,y:headY-9,width:6.8,height:10,rx:2},c,2.4);
    [0,1,2].forEach(function(k){
      el("circle",{cx:-5.2,cy:headY-7+k*3.4,r:1.2,fill:c},r);
      el("circle",{cx:5.2,cy:headY-7+k*3.4,r:1.2,fill:c},r);
    });
  }
  var I={
    /* micrófono de estudio: cápsula con rejilla, soporte en U y pie */
    mic:function(g,c){
      ln(g,"rect",{x:-6,y:-16,width:12,height:20,rx:6},c,2.2);
      ln(g,"path",{d:"M-4 -10.5h8M-4 -6h8M-4 -1.5h8"},c,2);
      ln(g,"path",{d:"M-10.5 -1v3a10.5 10.5 0 0 0 21 0v-3M0 13V17.5M-5.5 17.5h11"},c,2.2);
    },
    note:function(g,c){
      el("path",{d:"M-8 10V-10l16-4V8",fill:"none",stroke:c,"stroke-width":2.6,"stroke-linejoin":"round"},g);
      el("path",{d:"M-8 -10l16-4v6l-16 4z",fill:c},g);
      el("ellipse",{cx:-11,cy:11,rx:5.4,ry:4.2,fill:c},g);
      el("ellipse",{cx:5,cy:8.5,rx:5.4,ry:4.2,fill:c},g);
    },
    /* batería: dos platillos con pie, bombo con aro y barra de toms */
    drums:function(g,c){
      var k=el("g",{transform:"scale(.8) translate(0 1)"},g);
      ln(k,"path",{d:"M-17 -8V15M-21 15h8M17 -11V15M13 15h8"},c,2.2);
      el("ellipse",{cx:-17,cy:-10,rx:8.5,ry:2.2,fill:c},k);
      el("ellipse",{cx:17,cy:-13,rx:9,ry:2.3,fill:c},k);
      ln(k,"path",{d:"M-9.5 0.5V-4h19V0.5"},c,2.2);
      ln(k,"circle",{cx:0,cy:7,r:9},c,2.2);
      el("circle",{cx:0,cy:7,r:2.2,fill:c},k);
    },
    /* guitarra acústica: cuerpo en contorno con boca sólida, mástil y clavijero con clavijas */
    guitar:function(g,c){
      var r=el("g",{transform:"rotate(40) scale(.72) translate(0 9)"},g);
      ln(r,"path",{d:"M-6.5 -1C-6.5 -7 6.5 -7 6.5 -1C6.5 3 11.5 4 11.5 10.5C11.5 17 6.5 21 0 21C-6.5 21 -11.5 17 -11.5 10.5C-11.5 4 -6.5 3 -6.5 -1Z"},c,2.6);
      el("circle",{cx:0,cy:8,r:3.4,fill:c},r);
      neck(r,c,30,-30);
    },
    /* teclado: teclas blancas con teclas negras */
    piano:function(g,c){
      var w=34,h=22,x0=-w/2,kw=w/7;
      el("rect",{x:x0,y:-h/2,width:w,height:h,rx:3.5,fill:c},g);
      [1,2,4,5,6].forEach(function(k){
        el("line",{x1:x0+k*kw,x2:x0+k*kw,y1:2,y2:h/2,stroke:DK,"stroke-width":1.1},g);
      });
      el("line",{x1:x0+3*kw,x2:x0+3*kw,y1:-h/2,y2:h/2,stroke:DK,"stroke-width":1.1},g);
      [1,2,4,5,6].forEach(function(k){el("rect",{x:x0+k*kw-2.2,y:-h/2,width:4.4,height:13,rx:1.2,fill:DK},g)});
    },
    /* guitarra eléctrica: cuerpo en contorno con cuernos, pastillas, mástil y clavijero */
    bass:function(g,c){
      var r=el("g",{transform:"rotate(40) scale(.66) translate(0 14)"},g);
      ln(r,"path",{d:"M-4.5 -1C-4.5 -8 -12 -9 -11 -1C-14 4 -13 12 -8 16.5C-4 20 4 20 8 16.5C13 12 14 4 11 -1C12 -9 4.5 -8 4.5 -1Z"},c,2.8);
      ln(r,"path",{d:"M-4.5 4.5h9M-5 9h10M-4.5 13.5h9"},c,2.4);
      neck(r,c,40,-40);
    }
  };
  function icon(parent,name,x,y,c){var g=el("g",{transform:"translate("+x+" "+y+")"},parent);I[name](g,c);return g}
  function rpoly(p,r){
    var d="",n=p.length;
    for(var i=0;i<n;i++){
      var q=p[i],a=p[(i-1+n)%n],b=p[(i+1)%n];
      var u=function(s){var dx=s[0]-q[0],dy=s[1]-q[1],l=Math.sqrt(dx*dx+dy*dy);return [dx/l,dy/l]};
      var v1=u(a),v2=u(b);
      d+=(i?"L":"M")+(q[0]+v1[0]*r).toFixed(1)+" "+(q[1]+v1[1]*r).toFixed(1)+"Q"+q[0]+" "+q[1]+" "+(q[0]+v2[0]*r).toFixed(1)+" "+(q[1]+v2[1]*r).toFixed(1);
    }
    return d+"Z";
  }

  /* ===== 1. voz y música ===== */
  (function(){
    var s=document.getElementById("art0");defs(s,"0");var d=s.querySelector("defs");
    function lg(id,stops,x2,y2){var g=el("linearGradient",{id:id,x1:0,y1:0,x2:x2,y2:y2},d);stops.forEach(function(p){el("stop",{offset:p[0],"stop-color":p[1],"stop-opacity":p[2]},g)})}
    lg("mode-box0",[[0,"#fff",.09],[1,"#fff",.03]],1,1);
    lg("mode-pv0",[[0,"#2997FF",.16],[1,"#2997FF",.04]],1,1);
    lg("mode-pb0",[[0,"#ABB5B6",.14],[1,"#89969A",.05]],1,1);
    lg("mode-c1",[[0,"#D8DEDF",.5],[1,"#6CB6FF",.95]],1,0);
    lg("mode-c2",[[0,"#D8DEDF",.5],[1,"#ABB5B6",.95]],1,0);
    el("rect",{x:0,y:112,width:164,height:88,rx:20,fill:"url(#mode-box0)",stroke:"rgba(255,255,255,.14)"},s);
    wave(s,18,146,156,25,{c0:"#F5F5F7",c1:"#ABB5B6",step:6.4,w:3.8,jit:.35,env:function(t){return .18+.82*Math.pow(Math.abs(Math.sin(t*10.5+.4)),.9)*(.55+.45*Math.sin(t*3.3+.5))}});
    el("path",{d:"M165 156C204 156 202 97 243 97",fill:"none",stroke:"url(#mode-c1)","stroke-width":1.5},s);
    el("path",{d:"M165 156C204 156 202 200 243 200",fill:"none",stroke:"url(#mode-c2)","stroke-width":1.5},s);
    [[62,"mic","#F5F5F7","mode-pv0","#4DA9FF","#B9DCFF","#2997FF"],[165,"note","#BFC8CA","mode-pb0","#89969A","#E4E9EA","#ABB5B6"]].forEach(function(p,k){
      var cy=p[0]+35;
      el("rect",{x:243,y:p[0],width:232,height:70,rx:35,fill:"url(#mode-"+p[3]+")",stroke:"rgba(255,255,255,.17)"},s);
      el("circle",{cx:288,cy:cy,r:20,fill:p[6],opacity:.16,filter:"url(#mode-gb0)"},s);
      icon(s,p[1],288,cy,p[2]);
      wave(s,336,456,cy,22,{c0:p[4],c1:p[5],step:6.4,w:3.8,jit:.45,glow:"0",env:function(t){return .14+.86*Math.pow(Math.abs(Math.sin(t*(k?8.5:10)+(k?1.7:.2))),.85)*(.5+.5*Math.sin(t*3.2+k))}});
    });
  })();

  /* ===== 2. instrumentos: cinco láminas planas apiladas (mismo tamaño, solo cambia la altura) ===== */
  (function(){
    var s=document.getElementById("art1");defs(s,"1");var d=s.querySelector("defs");
    var L=[
      {ic:"mic",   c:"#C5CED0",e:"#E4E9EA",f:"#1B2125",s:"#4A545B"},
      {ic:"drums", c:"#A9BFD6",e:"#D3E1F0",f:"#1C2227",s:"#46535E"},
      {ic:"guitar",c:"#7FAAD8",e:"#B5D1F0",f:"#1A2229",s:"#3E5568"},
      {ic:"piano", c:"#4FA0EA",e:"#98C8FF",f:"#132330",s:"#2A6291"},
      {ic:"bass",  c:"#2997FF",e:"#7CC2FF",f:"#11293C",s:"#2991D2"}
    ];
    var H=46,STEP=43,Y0=42,INS=36,TL=48,TR=428;
    function grad(id,x2,y2,stops){var g=el("linearGradient",{id:id,x1:0,y1:0,x2:x2,y2:y2},d);stops.forEach(function(p){el("stop",{offset:p[0],"stop-color":p[1],"stop-opacity":p[2]},g)})}
    for(var i=4;i>=0;i--){
      var T=L[i];
      var top=Y0+STEP*i,cy=top+H/2;
      var tl=TL+INS,tr=TR-INS,bl=TL,br=TR;
      var face=rpoly([[tl,top],[tr,top],[br,top+H],[bl,top+H]],11);
      var shadow=rpoly([[tl+8,top+8],[tr-6,top+8],[br-6,top+H+8],[bl+8,top+H+8]],11);

      grad("mode-fc"+i,1,1,[[0,"#fff",.06],[1,"#fff",0]]);
      grad("mode-sh"+i,1,0,[[0,"#fff",0],[.2,"#fff",.12],[.36,"#fff",0],[.7,"#fff",0],[.85,"#fff",.06],[1,"#fff",0]]);
      grad("mode-lp"+i,1,0,[[0,T.s,0],[.2,T.s,1],[.8,T.s,1],[1,T.s,0]]);

      var grp=el("g",{},s);
      el("path",{d:shadow,fill:"#000",opacity:.4,filter:"url(#mode-gb1)"},grp);
      el("path",{d:face,fill:T.f},grp);
      el("path",{d:face,fill:"url(#mode-fc"+i+")"},grp);
      el("path",{d:face,fill:"url(#mode-sh"+i+")"},grp);
      el("path",{d:face,fill:"none",stroke:T.s,"stroke-opacity":.85,"stroke-width":1.2},grp);
      el("path",{d:"M"+(tl+10)+" "+(top+.8)+"L"+(tr-10)+" "+(top+.8),stroke:"#fff","stroke-opacity":.4,"stroke-width":1,"stroke-linecap":"round",fill:"none"},grp);
      el("rect",{x:bl+12,y:top+H-1.2,width:br-bl-24,height:1.2,rx:.6,fill:"url(#mode-lp"+i+")"},grp);

      var ix=TL-INS/2+56;
      icon(grp,T.ic,ix,cy,"#F5F5F7");
      var x0=ix+46,x1=x0+206;
      el("line",{x1:x0,x2:x1,y1:cy,y2:cy,stroke:T.e,"stroke-opacity":.3,"stroke-width":.8},grp);
      wave(grp,x0,x1,cy,12.5-i*.7,{c0:T.e,c1:T.c,step:6.6,w:4.2,op:.95,jit:.5,glow:"1",env:function(tt){
        return .1+.9*Math.pow(Math.sin(Math.PI*tt),1.1)*Math.pow(Math.abs(Math.sin(tt*(7+i*1.7)+i*1.3)),.7)}});
    }
  })();

  /* ===== 3. limpiar ruido ===== */
  (function(){
    var s=document.getElementById("art2");defs(s,"2");var d=s.querySelector("defs");
    var cy=150,pg=el("g",{},s);
    for(var i=0;i<300;i++){
      var x=rnd()*236,dens=1-x/300,sp=22+rnd()*(36+x*.12);
      var y=cy+(rnd()-.5)*2*sp*(.35+.65*rnd()),big=rnd()<.12;
      var c=el("circle",{cx:x.toFixed(1),cy:y.toFixed(1),r:(big?1.3+rnd()*.7:.45+rnd()*.7).toFixed(2),fill:"#D8DEDF","fill-opacity":(.12+.7*rnd()*(.5+dens*.5)).toFixed(2),"class":"dot"},pg);
      c.style.animationDelay=(rnd()*.3).toFixed(2)+"s";
    }
    wave(s,52,238,cy,50,{c0:"#ABB5B6",c1:"#F5F5F7",step:5.8,w:3.4,op:.92,jit:.65,env:function(t){
      return Math.min(1,.04+Math.pow(t,1.5)*(.35+.65*Math.abs(Math.sin(t*23+.6))))}});
    var vg=el("linearGradient",{id:"mode-vl",x1:0,y1:0,x2:0,y2:1},d);
    [[0,"#2997FF",0],[.18,"#7ab8ff",.9],[.5,"#EAF3FF",1],[.82,"#7ab8ff",.9],[1,"#2997FF",0]].forEach(function(p){el("stop",{offset:p[0],"stop-color":p[1],"stop-opacity":p[2]},vg)});
    el("rect",{x:235,y:36,width:14,height:228,fill:"url(#mode-vl)",filter:"url(#mode-gb2)",opacity:.42,"class":"sweep"},s);
    el("rect",{x:239.5,y:46,width:5,height:208,fill:"url(#mode-vl)",filter:"url(#mode-gl2)",opacity:.8},s);
    el("rect",{x:241.2,y:42,width:1.8,height:216,fill:"url(#mode-vl)"},s);
    var hl=el("linearGradient",{id:"mode-hl",x1:0,y1:0,x2:1,y2:0},d);
    el("stop",{offset:0,"stop-color":"#2997FF","stop-opacity":.95},hl);
    el("stop",{offset:1,"stop-color":"#0071E3","stop-opacity":.75},hl);
    el("path",{d:"M254 "+cy+"h22l4-6 4 12 5-17 5 21 5-12 4 7 5-5h18l4-5 4 9 3-5h14",fill:"none",stroke:"url(#mode-hl)","stroke-width":1.4,"stroke-linecap":"round","stroke-linejoin":"round",filter:"url(#mode-gl2)"},s);
    wave(s,334,436,cy,46,{c0:"#2997FF",c1:"#0A84FF",step:6.6,w:4,jit:.35,glow:"2",env:function(t){
      var k=Math.abs(Math.sin(t*8.4+.4))*(.3+.7*Math.exp(-Math.pow((t-.3)*2.6,2)));
      return .05+k*Math.sin(Math.PI*Math.min(1,t*1.15+.02))}});
    el("path",{d:"M440 "+cy+"h8l3-9 4 15 4-10 4 6 4-4h8l3-5 4 9 3-5h10",fill:"none",stroke:"url(#mode-hl)","stroke-width":1.3,"stroke-linecap":"round","stroke-linejoin":"round"},s);
  })();
})();
