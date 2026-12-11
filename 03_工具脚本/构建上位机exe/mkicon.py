from PIL import Image, ImageDraw, ImageFont
S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
# 圆角深色底
d.rounded_rectangle([8, 8, S-8, S-8], radius=54, fill=(20, 24, 32, 255),
                    outline=(240, 169, 58, 255), width=10)
# 外环（电机外圈）
d.ellipse([62, 62, S-62, S-62], outline=(240, 169, 58, 255), width=12)
# 中心小圆 + 三条辐条
d.ellipse([116, 116, 140, 140], fill=(240, 169, 58, 255))
import math
for k in range(3):
    a = math.radians(90 + k*120)
    x2 = 128 + 52*math.cos(a); y2 = 128 - 52*math.sin(a)
    d.line([128, 128, x2, y2], fill=(240, 169, 58, 255), width=11)
img.save(r"F:\Deep Seek Work\本末M6_上位机\02_上位机\_app.ico",
         sizes=[(256,256),(64,64),(48,48),(32,32),(16,16)])
print("icon ok")