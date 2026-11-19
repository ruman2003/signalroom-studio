"""Original silent world fixtures. Regenerate locally with FFmpeg, Pillow and NumPy."""
import math
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT=Path(__file__).resolve().parent
W,H,RATE=640,360,30


def font(size):
    for name in ["DejaVuSans-Bold.ttf","C:/Windows/Fonts/arialbd.ttf"]:
        try:
            return ImageFont.truetype(name,size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def backdrop():
    im=Image.new("RGB",(W,H))
    d=ImageDraw.Draw(im)
    for y in range(H):
        ratio=y/H
        d.line((0,y,W,y),fill=(int(14+25*ratio),int(29+20*ratio),int(54+24*ratio)))
    for i in range(0,W,42):
        d.line((i,0,i,H),fill=(32,55,76))
    for j in range(0,H,42):
        d.line((0,j,W,j),fill=(32,55,76))
    d.polygon([(20,320),(130,204),(218,251),(365,110),(469,175),(620,62)],outline=(87,128,146),width=4)
    d.rounded_rectangle((19,312,160,344),radius=5,fill=(23,37,59),outline=(84,110,137),width=1)
    d.text((31,319),"SECTOR   /   04",font=font(13),fill=(195,215,218))
    return im


def scene(name,t,base):
    img=base.copy()
    d=ImageDraw.Draw(img)
    if name=="quiet-map":
        if 4.0<=t<8.0:
            d.rounded_rectangle((37,30,295,94),radius=7,fill=(8,20,33),outline=(106,232,201),width=2)
            d.rectangle((37,42,41,81),fill=(94,242,197))
            d.text((54,45),"MAP UPDATED",font=font(26),fill=(240,249,239))
    elif name in {"reverse","facecam"}:
        d.line((130,250,585,250),fill=(121,144,156),width=5)
        d.polygon([(446,249),(456,212),(472,249)],fill=(188,96,63))
        if 3.8<=t<6.3:
            # The bright token reaches a marker and reverses; no game-engine cause is asserted.
            phase=t-3.8
            x=305+min(phase,2.3-phase)*125
            y=226-abs(math.sin(phase*3))*14
            d.ellipse((x-19,y-19,x+19,y+19),fill=(242,196,99),outline=(255,232,153),width=3)
            d.ellipse((x-9,y-9,x+9,y+9),fill=(72,72,73))
            d.line((x,y,x+11*math.cos(phase*8),y+11*math.sin(phase*8)),fill=(238,156,80),width=4)
        if name=="facecam":
            d.rounded_rectangle((491,18,621,114),radius=5,fill=(70,49,81),outline=(192,139,176),width=2)
            tilt=4*math.sin(t*1.5)
            lift=6*math.exp(-((t-5.2)/.45)**2)
            cx,cy=555+tilt,66-lift
            d.ellipse((cx-25,cy-28,cx+25,cy+27),fill=(207,156,134))
            d.pieslice((cx-25,cy-32,cx+25,cy+19),180,350,fill=(52,38,54))
            for offset in (-9,9):
                d.ellipse((cx+offset-2,cy-3,cx+offset+2,cy+1),fill=(46,35,53))
            d.arc((cx-8,cy+1,cx+8,cy+11+lift),5,170,fill=(91,48,66),width=2)
            d.arc((cx-30,cy-32,cx+30,cy+30),185,355,fill=(211,198,183),width=3)
            for offset in (-26,26):
                d.rounded_rectangle((cx+offset-3,cy-8,cx+offset+3,cy+7),radius=2,fill=(80,81,108))
    return img


def build(name):
    path=ROOT/"world"/f"{name}.mp4"
    args=["ffmpeg","-v","error","-nostdin","-y","-f","rawvideo","-pix_fmt","rgb24","-s",f"{W}x{H}","-r",str(RATE),
          "-i","pipe:0","-c:v","libx264","-crf","18","-threads","2","-preset","veryfast","-pix_fmt","yuv420p","-movflags","+faststart",str(path)]
    proc=subprocess.Popen(args,stdin=subprocess.PIPE)
    base=backdrop()
    with proc.stdin:
        for i in range(10*RATE):
            proc.stdin.write(scene(name,i/RATE,base).tobytes())
    if proc.wait():
        raise RuntimeError("Failed to encode fixture")
    return path


if __name__=="__main__":
    for case in ["quiet-map","reverse","facecam"]:
        build(case)
