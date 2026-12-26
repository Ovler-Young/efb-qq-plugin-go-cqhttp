import asyncio
import base64
import hashlib
import json
import logging
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from pathlib import Path
from typing import IO, Any, Dict, Optional, Union

import httpx
import pydub
from ehforwarderbot import Message, coordinator

logger = logging.getLogger(__name__)
_QQ_MEDIA_HOST = "multimedia.nt.qq.com.cn"
_SILK_DECODE_SECONDS = 30

# created by JogleLew and jqqqqqqqqqq, optimized based on Tim's emoji support, updated by xzsk2 to mobileqq v8.8.11
qq_emoji_list = {
    0: "😮",
    1: "😣",
    2: "😍",
    3: "😳",
    4: "😎",
    5: "😭",
    6: "☺️",
    7: "😷",
    8: "😴",
    9: "😭",
    10: "😰",
    11: "😡",
    12: "😝",
    13: "😃",
    14: "🙂",
    15: "🙁",
    16: "🤓",
    17: "[Empty]",
    18: "😤",
    19: "😨",
    20: "😏",
    21: "😊",
    22: "🙄",
    23: "😕",
    24: "🤤",
    25: "😪",
    26: "😨",
    27: "😓",
    28: "😬",
    29: "🤑",
    30: "✊",
    31: "😤",
    32: "🤔",
    33: "🤐",
    34: "😵",
    35: "😩",
    36: "💣",
    37: "💀",
    38: "🔨",
    39: "👋",
    40: "[Empty]",
    41: "😮",
    42: "💑",
    43: "🕺",
    44: "[Empty]",
    45: "[Empty]",
    46: "🐷",
    47: "[Empty]",
    48: "[Empty]",
    49: "🤷",
    50: "[Empty]",
    51: "[Empty]",
    52: "[Empty]",
    53: "🎂",
    54: "⚡",
    55: "💣",
    56: "🔪",
    57: "⚽️",
    58: "[Empty]",
    59: "💩",
    60: "☕️",
    61: "🍚",
    62: "[Empty]",
    63: "🌹",
    64: "🥀",
    65: "[Empty]",
    66: "❤️",
    67: "💔️",
    68: "[Empty]",
    69: "🎁",
    70: "[Empty]",
    71: "[Empty]",
    72: "[Empty]",
    73: "[Empty]",
    74: "🌞️",
    75: "🌃",
    76: "👍",
    77: "👎",
    78: "🤝",
    79: "✌️",
    80: "[Empty]",
    81: "[Empty]",
    82: "[Empty]",
    83: "[Empty]",
    84: "[Empty]",
    85: "🥰",
    86: "[怄火]",
    87: "[Empty]",
    88: "[Empty]",
    89: "🍉",
    90: "[Empty]",
    91: "[Empty]",
    92: "[Empty]",
    93: "[Empty]",
    94: "[Empty]",
    95: "[Empty]",
    96: "😅",
    97: "[擦汗]",
    98: "[抠鼻]",
    99: "👏",
    100: "[糗大了]",
    101: "😏",
    102: "😏",
    103: "😏",
    104: "🥱",
    105: "[鄙视]",
    106: "😭",
    107: "😭",
    108: "[阴险]",
    109: "😚",
    110: "🙀",
    111: "[可怜]",
    112: "🔪",
    113: "🍺",
    114: "🏀",
    115: "🏓",
    116: "❤️",
    117: "🐞",
    118: "[抱拳]",
    119: "[勾引]",
    120: "✊",
    121: "[差劲]",
    122: "🤟",
    123: "🚫",
    124: "👌",
    125: "[转圈]",
    126: "[磕头]",
    127: "[回头]",
    128: "[跳绳]",
    129: "👋",
    130: "[激动]",
    131: "[街舞]",
    132: "😘",
    133: "[左太极]",
    134: "[右太极]",
    135: "[Empty]",
    136: "[双喜]",
    137: "🧨",
    138: "🏮",
    139: "💰",
    140: "[K歌]",
    141: "🛍️",
    142: "📧",
    143: "[帅]",
    144: "👏",
    145: "🙏",
    146: "[爆筋]",
    147: "🍭",
    148: "🍼",
    149: "[下面]",
    150: "🍌",
    151: "🛩",
    152: "🚗",
    153: "🚅",
    154: "[车厢]",
    155: "[高铁右车头]",
    156: "🌥",
    157: "下雨",
    158: "💵",
    159: "🐼",
    160: "💡",
    161: "[风车]",
    162: "⏰",
    163: "🌂",
    164: "[彩球]",
    165: "💍",
    166: "🛋",
    167: "[纸巾]",
    168: "💊",
    169: "🔫",
    170: "🐸",
    171: "🍵",
    172: "[眨眼睛]",
    173: "😭",
    174: "[无奈]",
    175: "[卖萌]",
    176: "[小纠结]",
    177: "[喷血]",
    178: "[斜眼笑]",
    179: "[doge]",
    180: "[惊喜]",
    181: "[骚扰]",
    182: "😹",
    183: "[我最美]",
    184: "🦀",
    185: "[羊驼]",
    186: "[Empty]",
    187: "👻",
    188: "🥚",
    189: "[Empty]",
    190: "🌼",
    191: "[Empty]",
    192: "🧧",
    193: "😄",
    194: "😞",
    195: "[Empty]",
    196: "[Empty]",
    197: "[冷漠]",
    198: "[呃]",
    199: "👍",
    200: "👋",
    201: "👍",
    202: "[无聊]",
    203: "[托脸]",
    204: "[吃]",
    205: "💐",
    206: "😨",
    207: "[花痴]",
    208: "[小样儿]",
    209: "[Empty]",
    210: "😭",
    211: "[我不看]",
    212: "[托腮]",
    213: "[Empty]",
    214: "😙",
    215: "[糊脸]",
    216: "[拍头]",
    217: "[扯一扯]",
    218: "[舔一舔]",
    219: "[蹭一蹭]",
    220: "[拽炸天]",
    221: "[顶呱呱]",
    222: "🤗",
    223: "[暴击]",
    224: "🔫",
    225: "[撩一撩]",
    226: "[拍桌]",
    227: "👏",
    228: "[恭喜]",
    229: "🍻",
    230: "[嘲讽]",
    231: "[哼]",
    232: "[佛系]",
    233: "[掐一掐]",
    234: "😮",
    235: "[颤抖]",
    236: "[啃头]",
    237: "[偷看]",
    238: "[扇脸]",
    239: "[原谅]",
    240: "[喷脸]",
    241: "🎂",
    242: "[头撞击]",
    243: "[甩头]",
    244: "[扔狗]",
    245: "[加油必胜]",
    246: "[加油抱抱]",
    247: "[口罩护体]",
    248: "[Empty]",
    249: "[Empty]",
    250: "[Empty]",
    251: "[Empty]",
    252: "[Empty]",
    253: "[Empty]",
    254: "[Empty]",
    255: "[Empty]",
    256: "😲",
    257: "😟",
    258: "😍",
    259: "😳",
    260: "[搬砖中]",
    261: "[忙到飞起]",
    262: "[脑阔疼]",
    263: "[沧桑]",
    264: "[捂脸]",
    265: "[辣眼睛]",
    266: "[哦哟]",
    267: "[头秃]",
    268: "[问号脸]",
    269: "[暗中观察]",
    270: "[emm]",
    271: "[吃瓜]",
    272: "[呵呵哒]",
    273: "[我酸了]",
    274: "[太南了]",
    275: "[Empty]",
    276: "[辣椒酱]",
    277: "[汪汪]",
    278: "[汗]",
    279: "[打脸]",
    280: "[击掌]",
    281: "[无眼笑]",
    282: "[敬礼]",
    283: "[狂笑]",
    284: "[面无表情]",
    285: "[摸鱼]",
    286: "[魔鬼笑]",
    287: "[哦]",
    288: "[请]",
    289: "[睁眼]",
    290: "[敲开心]",
    291: "[震惊]",
    292: "[让我康康]",
    293: "[摸锦鲤]",
    294: "[期待]",
    295: "[拿到红包]",
    296: "[真好]",
    297: "[拜谢]",
    298: "[元宝]",
    299: "[牛啊]",
    300: "[胖三斤]",
    301: "[好闪]",
    302: "[左拜年]",
    303: "[右拜年]",
    304: "[红包包]",
    305: "[右亲亲]",
    306: "[牛气冲天]",
    307: "[喵喵]",
    308: "[求红包]",
    309: "[谢红包]",
    310: "[新年烟花]",
    311: "[打call]",
    312: "[变形]",
    313: "[嗑到了]",
    314: "[仔细分析]",
    315: "[加油]",
    316: "[我没事]",
    317: "[菜狗]",
    318: "[崇拜]",
    319: "[比心]",
    320: "[庆祝]",
    321: "[老色痞]",
    322: "[拒绝]",
    323: "[嫌弃]",
}

# original text copied from Tim
qq_emoji_text_list = {
    0: "[惊讶]",
    1: "[撇嘴]",
    2: "[色]",
    3: "[发呆]",
    4: "[得意]",
    5: "[流泪]",
    6: "[害羞]",
    7: "[闭嘴]",
    8: "[睡]",
    9: "[大哭]",
    10: "[尴尬]",
    11: "[发怒]",
    12: "[调皮]",
    13: "[呲牙]",
    14: "[微笑]",
    15: "[难过]",
    16: "[酷]",
    17: "[Empty]",
    18: "[抓狂]",
    19: "[吐]",
    20: "[偷笑]",
    21: "[可爱]",
    22: "[白眼]",
    23: "[傲慢]",
    24: "[饥饿]",
    25: "[困]",
    26: "[惊恐]",
    27: "[流汗]",
    28: "[憨笑]",
    29: "[悠闲]",
    30: "[奋斗]",
    31: "[咒骂]",
    32: "[疑问]",
    33: "[嘘]",
    34: "[晕]",
    35: "[折磨]",
    36: "[衰]",
    37: "[骷髅]",
    38: "[敲打]",
    39: "[再见]",
    40: "[Empty]",
    41: "[发抖]",
    42: "[爱情]",
    43: "[跳跳]",
    44: "[Empty]",
    45: "[Empty]",
    46: "[猪头]",
    47: "[Empty]",
    48: "[Empty]",
    49: "[拥抱]",
    50: "[Empty]",
    51: "[Empty]",
    52: "[Empty]",
    53: "[蛋糕]",
    54: "[闪电]",
    55: "[炸弹]",
    56: "[刀]",
    57: "[足球]",
    58: "[Empty]",
    59: "[便便]",
    60: "[咖啡]",
    61: "[饭]",
    62: "[Empty]",
    63: "[玫瑰]",
    64: "[凋谢]",
    65: "[Empty]",
    66: "[爱心]",
    67: "[心碎]",
    68: "[Empty]",
    69: "[礼物]",
    70: "[Empty]",
    71: "[Empty]",
    72: "[Empty]",
    73: "[Empty]",
    74: "[太阳]",
    75: "[月亮]",
    76: "[赞]",
    77: "[踩]",
    78: "[握手]",
    79: "[胜利]",
    80: "[Empty]",
    81: "[Empty]",
    82: "[Empty]",
    83: "[Empty]",
    84: "[Empty]",
    85: "[飞吻]",
    86: "[怄火]",
    87: "[Empty]",
    88: "[Empty]",
    89: "[西瓜]",
    90: "[Empty]",
    91: "[Empty]",
    92: "[Empty]",
    93: "[Empty]",
    94: "[Empty]",
    95: "[Empty]",
    96: "[冷汗]",
    97: "[擦汗]",
    98: "[抠鼻]",
    99: "[鼓掌]",
    100: "[糗大了]",
    101: "[坏笑]",
    102: "[左哼哼]",
    103: "[右哼哼]",
    104: "[哈欠]",
    105: "[鄙视]",
    106: "[委屈]",
    107: "[快哭了]",
    108: "[阴险]",
    109: "[亲亲]",
    110: "[吓]",
    111: "[可怜]",
    112: "[菜刀]",
    113: "[啤酒]",
    114: "[篮球]",
    115: "[乒乓]",
    116: "[示爱]",
    117: "[瓢虫]",
    118: "[抱拳]",
    119: "[勾引]",
    120: "[拳头]",
    121: "[差劲]",
    122: "[爱你]",
    123: "[NO]",
    124: "[OK]",
    125: "[转圈]",
    126: "[磕头]",
    127: "[回头]",
    128: "[跳绳]",
    129: "[挥手]",
    130: "[激动]",
    131: "[街舞]",
    132: "[献吻]",
    133: "[左太极]",
    134: "[右太极]",
    135: "[Empty]",
    136: "[双喜]",
    137: "[鞭炮]",
    138: "[灯笼]",
    139: "[发财]",
    140: "[K歌]",
    141: "[购物]",
    142: "[邮件]",
    143: "[帅]",
    144: "[喝彩]",
    145: "[祈祷]",
    146: "[爆筋]",
    147: "[棒棒糖]",
    148: "[喝奶]",
    149: "[下面]",
    150: "[香蕉]",
    151: "[飞机]",
    152: "[开车]",
    153: "[高铁左车头]",
    154: "[车厢]",
    155: "[高铁右车头]",
    156: "[多云]",
    157: "[下雨]",
    158: "[钞票]",
    159: "[熊猫]",
    160: "[灯泡]",
    161: "[风车]",
    162: "[闹钟]",
    163: "[打伞]",
    164: "[彩球]",
    165: "[钻戒]",
    166: "[沙发]",
    167: "[纸巾]",
    168: "[药]",
    169: "[手枪]",
    170: "[青蛙]",
    171: "[茶]",
    172: "[眨眼睛]",
    173: "[泪奔]",
    174: "[无奈]",
    175: "[卖萌]",
    176: "[小纠结]",
    177: "[喷血]",
    178: "[斜眼笑]",
    179: "[doge]",
    180: "[惊喜]",
    181: "[骚扰]",
    182: "[笑哭]",
    183: "[我最美]",
    184: "[河蟹]",
    185: "[羊驼]",
    186: "[Empty]",
    187: "[幽灵]",
    188: "[蛋]",
    189: "[Empty]",
    190: "[菊花]",
    191: "[Empty]",
    192: "[红包]",
    193: "[大笑]",
    194: "[不开心]",
    195: "[Empty]",
    196: "[Empty]",
    197: "[冷漠]",
    198: "[呃]",
    199: "[好棒]",
    200: "[拜托]",
    201: "[点赞]",
    202: "[无聊]",
    203: "[托脸]",
    204: "[吃]",
    205: "[送花]",
    206: "[害怕]",
    207: "[花痴]",
    208: "[小样儿]",
    209: "[Empty]",
    210: "[飙泪]",
    211: "[我不看]",
    212: "[托腮]",
    213: "[Empty]",
    214: "[啵啵]",
    215: "[糊脸]",
    216: "[拍头]",
    217: "[扯一扯]",
    218: "[舔一舔]",
    219: "[蹭一蹭]",
    220: "[拽炸天]",
    221: "[顶呱呱]",
    222: "[抱抱]",
    223: "[暴击]",
    224: "[开枪]",
    225: "[撩一撩]",
    226: "[拍桌]",
    227: "[拍手]",
    228: "[恭喜]",
    229: "[干杯]",
    230: "[嘲讽]",
    231: "[哼]",
    232: "[佛系]",
    233: "[掐一掐]",
    234: "[惊呆]",
    235: "[颤抖]",
    236: "[啃头]",
    237: "[偷看]",
    238: "[扇脸]",
    239: "[原谅]",
    240: "[喷脸]",
    241: "[生日快乐]",
    242: "[Empty]",
    243: "[Empty]",
    244: "[Empty]",
    245: "[Empty]",
    246: "[Empty]",
    247: "[Empty]",
    248: "[Empty]",
    249: "[Empty]",
    250: "[Empty]",
    251: "[Empty]",
    252: "[Empty]",
    253: "[Empty]",
    254: "[Empty]",
    255: "[Empty]",
}

# Names of the QQ faces newer than qq_emoji_list (ids above 323), from the QFace index.
qq_face_names = {
    324: "[吃糖]",
    325: "[惊吓]",
    326: "[生气]",
    332: "[举牌牌]",
    333: "[烟花]",
    334: "[虎虎生威]",
    336: "[豹富]",
    337: "[花朵脸]",
    338: "[我想开了]",
    339: "[舔屏]",
    341: "[打招呼]",
    342: "[酸Q]",
    343: "[我方了]",
    344: "[大怨种]",
    345: "[红包多多]",
    346: "[你真棒棒]",
    347: "[大展宏兔]",
    348: "[福萝卜]",
    349: "[坚强]",
    350: "[贴贴]",
    351: "[敲敲]",
    352: "[咦]",
    353: "[拜托]",
    354: "[尊嘟假嘟]",
    355: "[耶]",
    356: "[666]",
    357: "[裂开]",
    358: "[骰子]",
    359: "[包剪锤]",
    360: "[亲亲]",
    361: "[狗狗笑哭]",
    362: "[好兄弟]",
    363: "[狗狗可怜]",
    364: "[超级赞]",
    365: "[狗狗生气]",
    366: "[芒狗]",
    367: "[狗狗疑问]",
    368: "[奥特笑哭]",
    369: "[彩虹]",
    370: "[祝贺]",
    371: "[冒泡]",
    372: "[气呼呼]",
    373: "[忙]",
    374: "[波波流泪]",
    375: "[超级鼓掌]",
    376: "[跺脚]",
    377: "[嗨]",
    378: "[企鹅笑哭]",
    379: "[企鹅流泪]",
    380: "[真棒]",
    381: "[路过]",
    382: "[emo]",
    383: "[企鹅爱心]",
    384: "[晚安]",
    385: "[太气了]",
    386: "[呜呜呜]",
    387: "[太好笑]",
    388: "[太头疼]",
    389: "[太赞了]",
    390: "[太头秃]",
    391: "[太沧桑]",
    392: "[龙年快乐]",
    393: "[新年中龙]",
    394: "[新年大龙]",
    395: "[略略略]",
    396: "[狼狗]",
    397: "[抛媚眼]",
    398: "[超级ok]",
    399: "[tui]",
    400: "[快乐]",
    401: "[超级转圈]",
    402: "[别说话]",
    403: "[出去玩]",
    404: "[闪亮登场]",
    405: "[好运来]",
    406: "[姐是女王]",
    407: "[我听听]",
    408: "[臭美]",
    409: "[送你花花]",
    410: "[么么哒]",
    411: "[一起嗨]",
    412: "[开心]",
    413: "[摇起来]",
    415: "[划龙舟]",
    416: "[中龙舟]",
    417: "[大龙舟]",
    418: "[填罐罐]",
    419: "[火车]",
    420: "[中火车]",
    421: "[大火车]",
    422: "[粽于等到你]",
    423: "[复兴号]",
    424: "[续标识]",
    425: "[求放过]",
    426: "[玩火]",
    427: "[偷感]",
    428: "[收到]",
    429: "[蛇年快乐]",
    430: "[蛇身]",
    431: "[蛇尾]",
    432: "[灵蛇献瑞]",
    433: "[大鸽]",
    434: "[鸽来了]",
    435: "[关我鸟事]",
    436: "[跟鸽走]",
    437: "[鸽鸽生气]",
    438: "[可靠]",
    439: "[鸽瞅瞅]",
    440: "[鸽喜欢]",
    441: "[相信鸽]",
    442: "[鸽王]",
    443: "[戳一下]",
    444: "[超级6]",
    445: "[比个心]",
    446: "[超级心碎]",
    447: "[太赞了]",
    448: "[放大招]",
    449: "[+1]",
    450: "[撇嘴]",
    451: "[色]",
    452: "[微笑]",
    453: "[发呆]",
    454: "[得意]",
    455: "[害羞]",
    456: "[闭嘴]",
    457: "[睡]",
    458: "[我吗]",
    459: "[优雅]",
    460: "[硬撑]",
    461: "[宕机]",
    462: "[无语]",
    463: "[新年快乐]",
    464: "[马上到]",
    465: "[拆红包]",
    466: "[羞羞哒]",
    467: "[摇花手]",
    468: "[失眠]",
    469: "[坚毅]",
    470: "[马到成功]",
    471: "[深情]",
    472: "[心动]",
    473: "[爱意]",
    474: "[给你一拳]",
    475: "[干饭]",
    476: "[不是吧]",
    477: "[你懂的]",
    478: "[对的对的]",
    479: "[不对不对]",
    480: "[散味儿]",
    481: "[学习]",
    482: "[热化了]",
    483: "[略]",
    484: "[比爱心]",
    485: "[开学啦]",
    486: "[开学啦2]",
    487: "[开学啦3]",
    488: "[开学大吉]",
    489: "[知识增加]",
    490: "[能送我吗]",
    491: "[自信学霸]",
    492: "[让我细品]",
    493: "[又是早八]",
    494: "[举杯邀月]",
    495: "[兔来]",
    496: "[阴晴圆缺]",
    497: "[休假了]",
    498: "[中!]",
    499: "[观月C位]",
    500: "[秋秋赏月]",
    501: "[秋秋之约]",
    502: "[秋秋泛舟]",
    503: "[秋愿达成]",
    504: "[同你玩]",
    505: "[送花花]",
    506: "[捡到宝了]",
    507: "[被发现了]",
    508: "[马可波罗]",
    509: "[李白]",
    510: "[妲己]",
    511: "[朵莉亚]",
    512: "[王者召唤]",
    513: "[王者开大]",
    514: "[王者连招]",
    515: "[王者再战]",
    524: "[朵莉亚]",
}

qq_sface_list = {
    1: "[拜拜]",
    2: "[鄙视]",
    3: "[菜刀]",
    4: "[沧桑]",
    5: "[馋了]",
    6: "[吃惊]",
    7: "[微笑]",
    8: "[得意]",
    9: "[嘚瑟]",
    10: "[瞪眼]",
    11: "[震惊]",
    12: "[鼓掌]",
    13: "[害羞]",
    14: "[好的]",
    15: "[惊呆了]",
    16: "[静静看]",
    17: "[可爱]",
    18: "[困]",
    19: "[脸红]",
    20: "[你懂的]",
    21: "[期待]",
    22: "[亲亲]",
    23: "[伤心]",
    24: "[生气]",
    25: "[摇摆]",
    26: "[帅]",
    27: "[思考]",
    28: "[震惊哭]",
    29: "[痛心]",
    30: "[偷笑]",
    31: "[挖鼻孔]",
    32: "[抓狂]",
    33: "[笑着哭]",
    34: "[无语]",
    35: "[捂脸]",
    36: "[喜欢]",
    37: "[笑哭]",
    38: "[疑惑]",
    39: "[赞]",
    40: "[眨眼]",
}


# Where the Telegram master reads custom emoji inside a message text: [(start, end, custom_emoji_id), ...].
CUSTOM_EMOJI_VENDOR_KEY = "blueset.telegram.custom_emoji"

# Set to True on the message of a picture that QQ marks as a sticker; the Telegram master then sends the picture as one.
QQ_STICKER_VENDOR_KEY = "blueset.telegram.qq_sticker"

# The Telegram master sets it to True on an animation that is a sticker in Telegram.
TELEGRAM_STICKER_VENDOR_KEY = "blueset.telegram.sticker"

# Which sticker of QQ's shop the message is: {"series": id of its series, "sticker": its own id}.
QQ_SHOP_STICKER_VENDOR_KEY = "blueset.telegram.qq_shop_sticker"

# When the message was originally sent (Unix time), if it is delivered late; the Telegram master then shows it.
SOURCE_TIME_VENDOR_KEY = "blueset.telegram.source_time"

# When the event says the message was sent (Unix time), late or not; unlike the source time it is not for display.
SENT_TIME_VENDOR_KEY = "blueset.telegram.sent_time"

# On each message made from a QQ message that became several, in QQ's order:
# {"id": the QQ message id, "number": 1 to total, "total": how many there are}.
MESSAGE_PART_VENDOR_KEY = "blueset.telegram.message_part"

# On each message made from a QQ message that answers another one: the uid of the answered message, for the log of the
# Telegram master. The text quotes that message already; with a `target`, Telegram would show the reply a second time.
REPLY_TO_VENDOR_KEY = "blueset.telegram.reply_to"


def set_source_time(msg: Message, context: dict[str, Any]):
    """Pass on the `source_time` of the event `msg` was made from; events that arrive live have none."""
    if "source_time" in context:
        msg.vendor_specific[SOURCE_TIME_VENDOR_KEY] = context["source_time"]


def load_qq_face_map(path: Path) -> Dict[int, Dict[str, str]]:
    """
    Read the QQ face -> Telegram custom emoji map: `{"<face id>": {"custom_emoji_id": ..., "emoji": ...}}`.

    Returns `{face id: {"custom_emoji_id", "emoji"}}`; a missing or unreadable file, or an entry that is not
    well formed, is left out so that the face keeps its text.
    """
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("Could not read the QQ face map %s", path, exc_info=True)
        return {}
    faces: Dict[int, Dict[str, str]] = {}
    for key, entry in raw.items() if isinstance(raw, dict) else ():
        try:
            face_id = int(key)
            custom_emoji_id, emoji = entry["custom_emoji_id"], entry["emoji"]
        except (ValueError, TypeError, KeyError):
            continue
        if isinstance(custom_emoji_id, str) and custom_emoji_id and isinstance(emoji, str) and emoji:
            faces[face_id] = {"custom_emoji_id": custom_emoji_id, "emoji": emoji}
    return faces


class DownloadTooLargeError(Exception):
    """Raised when a download exceeds the configured size limit."""


# Why the last download of the running task failed. The message wrappers only tell that it did.
download_error: ContextVar[str] = ContextVar("download_error", default="no picture or video at the address")

# What Chrome on an Android phone sends with every web request. The "Not)A;Brand" part and the order of the three names
# go with the version: Chromium computes them from it (GenerateBrandVersionList in user_agent_utils.cc).
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/160.0.0.0 Mobile Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "sec-ch-ua": '"Chromium";v="160", "Google Chrome";v="160", "Not)A;Brand";v="99"',
    "sec-ch-ua-mobile": "?1",
    "sec-ch-ua-platform": '"Android"',
}

# Headers for all downloads of the running task and their retries. None, for our own server, leaves httpx's own.
download_headers = ContextVar("download_headers", default=BROWSER_HEADERS)


def normalize_qq_download_url(url: str) -> str:
    """
    Normalize QQ download URLs by replacing IP addresses with multimedia.nt.qq.com.cn domain.
    This improves connectivity and fixes SSL certificate validation issues.

    Examples:
    - https://43.128.17.103/download?... -> https://multimedia.nt.qq.com.cn/download?...
    - https://c2cpicdw.qpic.cn/download?... -> https://multimedia.nt.qq.com.cn/download?...
    """
    # Group-file URLs use a signed ftn_handler endpoint whose host must remain intact.
    if "/ftn_handler/" in url:
        return url

    # Replace IP addresses (with or without port) with NTQQ domain
    url = re.sub(r"https?://\d+\.\d+\.\d+\.\d+(:\d+)?/", f"https://{_QQ_MEDIA_HOST}/", url)

    # Also replace problematic qpic.cn domains with better NTQQ domain
    url = url.replace("c2cpicdw.qpic.cn", _QQ_MEDIA_HOST)
    url = url.replace("gchat.qpic.cn", _QQ_MEDIA_HOST)

    return url


async def async_get_file(url: str) -> IO:
    # Normalize URL to use NTQQ domain for better connectivity
    url = normalize_qq_download_url(url)

    temp_file = tempfile.NamedTemporaryFile()
    try:
        async with httpx.AsyncClient(headers=download_headers.get()) as client:
            resp = await client.get(url)
            temp_file.write(resp.content)
            if temp_file.seek(0, 2) <= 0:
                raise EOFError("File downloaded is Empty")
            temp_file.seek(0)
    except Exception as e:
        temp_file.close()
        raise e
    return temp_file


# The rkey of the newest appid=1407 URL that downloaded fine, with the time it did.
# A URL whose own rkey has expired (400) is retried once, with a single GET, using it.
_FRESH_RKEY_MAX_AGE = 50 * 60
_FRESH_RKEY_WAIT = 15.0
_RKEY_PARAM = re.compile(r"(?<=[?&])rkey=([^&]*)")
_fresh_rkey: Optional[tuple[str, float]] = None
_RKEY_IN_TEXT = re.compile(r"([?&])rkey=[^&\s'\"]*(&?)")


def without_rkey(text: object) -> str:
    """Drop rkey parameters from a URL or message, so keys never reach the logs."""
    return _RKEY_IN_TEXT.sub(lambda match: match.group(1) if match.group(2) else "", str(text))


_IMAGE_CQ_CODE = re.compile(r"\[CQ:image(?:,[^\]]*)?\]")


def image_cq_codes_to_placeholder(text: str) -> str:
    """Replace image CQ codes in quoted text, which carry the image URL and its rkey."""
    return _IMAGE_CQ_CODE.sub("[Image]", text)


def _rkey_of_1407_url(url: str) -> Optional[str]:
    if urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("appid") != ["1407"]:
        return None
    match = _RKEY_PARAM.search(url)
    return match.group(1) if match else None


def _remember_rkey(url: str) -> None:
    global _fresh_rkey
    rkey = _rkey_of_1407_url(url)
    if rkey and (_fresh_rkey is None or _fresh_rkey[0] != rkey):
        _fresh_rkey = (rkey, time.monotonic())


def _remembered_rkey_for(url: str) -> Optional[str]:
    """Return a remembered rkey that differs from the URL's own and is young enough to still work."""
    own = _rkey_of_1407_url(url)
    if own is None:
        return None
    if _fresh_rkey and time.monotonic() - _fresh_rkey[1] < _FRESH_RKEY_MAX_AGE:
        return _fresh_rkey[0] if _fresh_rkey[0] != own else None
    return None


async def _fresh_rkey_for(url: str) -> Optional[str]:
    """Wait a bounded time for a good 1407 download to provide a remembered rkey.

    Used when the QQ client has no /get_rkey endpoint.
    """
    if _rkey_of_1407_url(url) is None:
        return None
    deadline = time.monotonic() + _FRESH_RKEY_WAIT
    while True:
        remembered = _remembered_rkey_for(url)
        if remembered:
            return remembered
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.5)


# Fresh rkeys from the QQ client's /get_rkey, by rkey type (20 for group images, 10 for private ones).
# The client caches its own keys and hands each out until 5 minutes before it expires, so keeping a key
# here for at most 5 minutes means it is never used after it has expired.
_RKEY_TYPES = {1407: 20, 1406: 10}
_RKEY_MAX_AGE = 5 * 60
_RKEY_FETCH_TIMEOUT = 10.0
_rkey_fetcher: Optional[Callable[[], Awaitable[Any]]] = None
_rkey_cache: dict[int, tuple[str, float]] = {}
_rkey_fetch_lock: Optional[asyncio.Lock] = None


def set_rkey_fetcher(fetcher: Optional[Callable[[], Awaitable[Any]]]) -> None:
    """Install the coroutine that returns the QQ client's /get_rkey payload."""
    global _rkey_fetcher
    _rkey_fetcher = fetcher


def _rkey_records(payload: Any) -> dict[int, str]:
    """Read {type: rkey} from /get_rkey's envelope, its data list, or a bare list."""
    if isinstance(payload, dict):
        payload = payload.get("data")
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, (list, tuple)):
        return {}
    records: dict[int, str] = {}
    for record in payload:
        if not isinstance(record, dict):
            continue
        try:
            key_type = int(record.get("type"))
        except (TypeError, ValueError):
            continue
        rkey = record.get("rkey")
        if rkey:
            records[key_type] = str(rkey)
    return records


async def get_fresh_rkey(appid: Optional[int], max_age: float = _RKEY_MAX_AGE) -> Optional[str]:
    """Return a cached rkey of the type <appid> uses, fetching both types at most once per max_age."""
    global _rkey_fetch_lock
    key_type = _RKEY_TYPES.get(appid)  # type: ignore[arg-type]
    if key_type is None:
        return None
    cached = _rkey_cache.get(key_type)
    if cached and time.monotonic() - cached[1] < max_age:
        return cached[0]
    fetcher = _rkey_fetcher
    if fetcher is None:
        return None
    if _rkey_fetch_lock is None:
        _rkey_fetch_lock = asyncio.Lock()
    async with _rkey_fetch_lock:
        cached = _rkey_cache.get(key_type)
        if cached and time.monotonic() - cached[1] < max_age:
            return cached[0]
        try:
            payload = await asyncio.wait_for(fetcher(), timeout=_RKEY_FETCH_TIMEOUT)
        except Exception as e:
            logger.warning("Could not fetch a fresh rkey: %s", e)
            return None
        records = _rkey_records(payload)
        stamp = time.monotonic()
        for record_type, rkey in records.items():
            _rkey_cache[record_type] = (rkey, stamp)
        return records.get(key_type)


def _appid_of(url: str) -> Optional[int]:
    values = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("appid")
    try:
        return int(values[0]) if values else None
    except (TypeError, ValueError):
        return None


def _fileid_appid(url: str) -> Optional[int]:
    """Return the appid in field 4 of the URL's base64 fileid; the URL's own appid label can disagree."""
    values = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("fileid")
    fileid = values[0] if values else ""
    if not fileid or fileid.isdigit():
        return None
    try:
        data = base64.urlsafe_b64decode(fileid + "=" * (-len(fileid) % 4))
    except ValueError:
        return None
    pos = 0

    def varint() -> int:
        nonlocal pos
        number = shift = 0
        while True:
            byte = data[pos]
            pos += 1
            number |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return number

    try:
        while pos < len(data):
            tag = varint()
            if tag & 7 == 0:
                value = varint()
                if tag >> 3 == 4:
                    return value if value in _RKEY_TYPES else None
            elif tag & 7 == 2:
                length = varint()
                pos += length
            else:
                return None
    except IndexError:
        pass
    return None


async def async_get_file_with_limit(
    url: str,
    max_bytes: Optional[int] = None,
    errcount: int = 0,
    *,
    headers: Optional[dict] = None,
    _normalize: bool = True,
    _single: bool = False,
) -> IO:
    """
    Stream download a file with an optional byte ceiling.
    Raises DownloadTooLargeError if Content-Length > max_bytes or streamed bytes exceed max_bytes.

    Retry strategy:
    HTTPS /download links with a supplied IP try that CDN node first, then the hostname.
    Other links try the normalized URL first, then the original. A 400 can trigger an
    alternative appid attempt (1406 <-> 1407). A first-attempt 400 on a URL with an rkey is also tried once
    with a fresh rkey (from /get_rkey, else from a recent good 1407 download); that retry (`_single`) is one
    GET and does not retry on failure.

    `headers` go with the first GET only. No retry and no redirect takes a login in them to another address.
    """
    use_cdn_ip = bool(re.match(r"https://(?:\d+\.){3}\d+(?::\d+)?/download(?:\?|$)", url))
    retry_url = url
    if _normalize:
        normalized_url = normalize_qq_download_url(url)
        if use_cdn_ip:
            retry_url = normalized_url
        else:
            url = normalized_url

    temp_file = tempfile.NamedTemporaryFile()
    if errcount > 2:
        logger.error(f"Max retries exceeded for {without_rkey(url)}")
        temp_file.close()
        raise httpx.HTTPError("Max retries exceeded")
    try:
        timeout = httpx.Timeout(30.0, connect=10.0)
        headers = {"Host": _QQ_MEDIA_HOST} if use_cdn_ip else headers
        extensions = {"sni_hostname": _QQ_MEDIA_HOST} if use_cdn_ip else None
        async with httpx.AsyncClient(timeout=timeout, headers=download_headers.get()) as client:
            async with client.stream("GET", url, headers=headers, extensions=extensions) as resp:
                resp.raise_for_status()
                cl = resp.headers.get("Content-Length")
                if max_bytes is not None and cl is not None:
                    try:
                        if int(cl) > max_bytes:
                            raise DownloadTooLargeError(f"Content-Length {cl} exceeds limit {max_bytes}")
                    except ValueError:
                        pass  # malformed header; ignore and stream-check

                total = 0
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if max_bytes is not None and total > max_bytes:
                        raise DownloadTooLargeError(f"Downloaded {total} exceeds limit {max_bytes}")
                    temp_file.write(chunk)

                if temp_file.seek(0, 2) <= 0:
                    raise EOFError("File downloaded is Empty")
                temp_file.seek(0)
        _remember_rkey(url)
        temp_file.downloaded_url = url
    except httpx.HTTPStatusError as e:
        download_error.set(f"HTTP {e.response.status_code}")
        if _single or (e.response.status_code == 404 and retry_url == url):
            # A missing file stays missing; with no other URL to try, retrying only repeats the 404.
            temp_file.close()
            raise
        if e.response.status_code == 400:
            fresh_rkey = None
            own_rkey = _RKEY_PARAM.search(url)
            # The fileid's own appid decides the key type and the retry URL; the URL's label may be wrong.
            fileid_appid = _fileid_appid(url)
            relabel = fileid_appid is not None and fileid_appid != _appid_of(url)
            if errcount == 0 and own_rkey:
                fresh_rkey = await get_fresh_rkey(fileid_appid or _appid_of(url))
                if not fresh_rkey and not relabel:
                    # Without /get_rkey, wait for a good 1407 download; with it, never block.
                    if _rkey_fetcher is None:
                        fresh_rkey = await _fresh_rkey_for(url)
                    else:
                        fresh_rkey = _remembered_rkey_for(url)
                if fresh_rkey == own_rkey.group(1):
                    # The URL already carries the current key, so the 400 has another cause.
                    fresh_rkey = None
            if fresh_rkey:
                logger.warning(f"Retrying {without_rkey(url)} with a fresh rkey.")
                try:
                    temp_file.close()
                    fresh_url = _RKEY_PARAM.sub(f"rkey={fresh_rkey}", url)
                    if relabel:
                        fresh_url = re.sub(r"(?<=[?&])appid=\d*", f"appid={fileid_appid}", fresh_url)
                    return await async_get_file_with_limit(
                        fresh_url,
                        max_bytes=max_bytes,
                        errcount=errcount + 1,
                        _normalize=False,
                        _single=True,
                    )
                except DownloadTooLargeError:
                    raise
                except Exception as retry_error:
                    logger.error(f"Failed to download image with fresh rkey: {without_rkey(retry_error)}")
            logger.warning(f"Appid mismatch for {without_rkey(url)}, attempting retry with alternative appid.")
            # Extract appid from the URL
            parsed_url = urllib.parse.urlparse(url)
            query_params = urllib.parse.parse_qs(parsed_url.query)

            original_appid = query_params.get("appid", [None])[0]

            # Determine the alternative appid
            alternative_appid = None
            if original_appid == "1407":
                alternative_appid = "1406"
            elif original_appid == "1406":
                alternative_appid = "1407"

            if alternative_appid:
                current_query_params = query_params.copy()
                current_query_params["appid"] = [alternative_appid]

                # Reconstruct the URL with the alternative appid
                new_query_string = urllib.parse.urlencode(current_query_params, doseq=True)
                new_image_link = parsed_url._replace(query=new_query_string).geturl()

                try:
                    temp_file = await async_get_file_with_limit(
                        new_image_link,
                        max_bytes=max_bytes,
                        errcount=errcount + 1,
                        _normalize=False,
                    )
                    return temp_file
                except Exception as e:
                    logger.error(f"Failed to download image with alternative appid: {without_rkey(e)}")
        if e.response.status_code == 302 and "/club/item/parcel/item/" in url:
            # QQ has only the still picture of this shop sticker.
            retry_url = url.replace("/raw300.gif", "/300x300.png")
        # For other HTTP errors, fall through to retry logic below
        temp_file.close()
        temp_file = await async_get_file_with_limit(
            retry_url,
            max_bytes=max_bytes,
            errcount=errcount + 1,
            _normalize=_normalize and retry_url == url,
        )
    except Exception as e:
        download_error.set(repr(e))
        if _single:
            temp_file.close()
            raise
        logger.error(f"Unexpected error for {without_rkey(url)}: {without_rkey(e)}")
        temp_file.close()
        # Retry with incremented error count
        temp_file = await async_get_file_with_limit(
            retry_url,
            max_bytes=max_bytes,
            errcount=errcount + 1,
            _normalize=_normalize and retry_url == url,
        )
    return temp_file


# Optional local content-MD5 index (efb_qq_plugin_go_cqhttp.image_cache).
_image_cache: Optional[Any] = None


def set_image_cache(index: Optional[Any]) -> None:
    """Install the local image cache index that is checked before an image is downloaded."""
    global _image_cache
    _image_cache = index


def _reset_image_cache() -> None:
    set_image_cache(None)


_IMAGE_FILE_MD5 = re.compile(r"([0-9A-Fa-f]{32})\.image", re.IGNORECASE)
_GCHATPIC_MD5 = re.compile(r"/gchatpic_new/[^/]+/[^/]*-([0-9A-Fa-f]{32})/")


def image_md5(url: str, file_name: Optional[str] = None) -> Optional[str]:
    """The image MD5 from an <md5>.image file name, else from a gchatpic_new URL path."""
    match = _IMAGE_FILE_MD5.fullmatch(file_name or "") or _GCHATPIC_MD5.search(url or "")
    return match.group(1).upper() if match else None


async def cached_image(url: str, file_name: Optional[str] = None, max_bytes: Optional[int] = None) -> Optional[IO]:
    """Return a local file whose content MD5 matches the image's MD5, if the cache index has one."""
    index = _image_cache
    md5 = image_md5(url, file_name)
    if not index or not md5:
        return None
    try:
        file_obj = await asyncio.to_thread(index.read, md5, max_bytes)
    except Exception as e:
        logger.warning("Local image cache lookup failed for %s: %s", md5, e)
        return None
    if file_obj is not None:
        logger.info("Recovered image from local cache: %s", md5)
    return file_obj


def _file_md5(file_obj: IO) -> str:
    digest = hashlib.md5()
    file_obj.seek(0)
    for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
        digest.update(chunk)
    file_obj.seek(0)
    return digest.hexdigest().upper()


async def retry_image_by_md5(
    url: str, file_name: Optional[str] = None, max_bytes: Optional[int] = None
) -> Optional[IO]:
    """Try a failed image once more at gchatpic_new/0/0-0-<MD5>, which needs only the image MD5.

    Older group images whose own URL answers 400 (download?appid=1407&fileid=<number>) still download there.
    Returns the file only when its MD5 matches, else None so the caller keeps its failure text.
    Raises DownloadTooLargeError when the image is over max_bytes.
    """
    md5 = image_md5(url, file_name)
    if md5 is None or f"/GCHATPIC_NEW/0/0-0-{md5}/" in url.upper():
        return None
    md5_url = f"https://gchat.qpic.cn/gchatpic_new/0/0-0-{md5}/0?term=2"
    try:
        file_obj = await async_get_file_with_limit(md5_url, max_bytes=max_bytes, _normalize=False, _single=True)
    except DownloadTooLargeError:
        raise
    except Exception as e:
        logger.warning("Image retry by MD5 failed for %s: %s", md5_url, e)
        return None
    if await asyncio.to_thread(_file_md5, file_obj) == md5:
        logger.info("Recovered image by MD5: %s", md5_url)
        return file_obj
    logger.warning("Image retry by MD5 returned a different file: %s", md5_url)
    file_obj.close()
    return None


def sync_get_file(url: str) -> IO:
    url = normalize_qq_download_url(url)

    temp_file = tempfile.NamedTemporaryFile()
    try:
        resp = httpx.get(url, headers=BROWSER_HEADERS)
        temp_file.write(resp.content)
        if temp_file.seek(0, 2) <= 0:
            raise EOFError("File downloaded is Empty")
        temp_file.seek(0)
    except Exception as e:
        temp_file.close()
        raise e
    return temp_file


async def cq_get_image(image_link: str, max_bytes: Optional[int] = None) -> Optional[IO]:
    """
    Download image from QQ with optional size limit.
    """

    try:
        if max_bytes is None:
            return await async_get_file(image_link)
        return await async_get_file_with_limit(image_link, max_bytes=max_bytes)
    except DownloadTooLargeError:
        # Caller will handle over-limit by sending a placeholder message
        raise
    except Exception as e:
        logger.warning("File download failed.")
        logger.warning(without_rkey(e))
        logger.warning(f"URL: {without_rkey(image_link)}")
        return None


async def async_send_messages_to_master(msg: Message):
    """
    Send message to master, if the message contains a file, the file will
    be closed after sending NO MATTER WHAT.
    """

    try:
        await asyncio.to_thread(coordinator.send_message, msg)
    finally:
        if msg.file:
            msg.file.close()


def process_quote_text(text, max_length):
    """
    Simple wrapper for processing quoted text
    """

    qt_txt = "%s" % text
    if max_length > 0:
        tgt_text = qt_txt[:max_length]
        if len(qt_txt) >= max_length:
            tgt_text += "…"
        tgt_text = "「%s」" % tgt_text
    elif max_length < 0:
        tgt_text = "「%s」" % qt_txt
    else:
        tgt_text = ""
    return tgt_text


def coolq_text_encode(text: str):
    """
    Escape special characters for CQ Code text
    """

    expr = (("&", "&amp;"), ("[", "&#91;"), ("]", "&#93;"))
    for r in expr:
        text = text.replace(*r)
    return text


def coolq_para_encode(text: str):
    """
    Escape special characters for CQ Code parameters
    """

    expr = (("&", "&amp;"), ("[", "&#91;"), ("]", "&#93;"), (",", "&#44;"))
    for r in expr:
        text = text.replace(*r)
    return text


def param_spliter(str_param):
    """
    UNUSED, split parameters: key=value;key=value;key=value
    """

    params = str_param.split(";")
    param = {}
    for _k in params:
        key, value = _k.strip().split("=")
        param[key] = value
    return param


async def download_file(download_url: str) -> Union[IO, str]:
    try:
        return await async_get_file(download_url)
    except Exception as e:
        logger.warning("Error occurs when downloading files: " + without_rkey(e))
        return "Error occurs when downloading files: " + str(e)


async def download_file_with_limit(download_url: str, max_bytes: int) -> IO:
    """
    Download with size ceiling; raises DownloadTooLargeError on exceed, or other exceptions on error.
    """
    return await async_get_file_with_limit(download_url, max_bytes=max_bytes)


def download_user_avatar(uid: str):
    url = "https://q1.qlogo.cn/g?b=qq&nk={}&s=0".format(uid)
    try:
        return sync_get_file(url)
    except Exception as e:
        logger.warning("Error occurs when downloading files: " + str(e))
        raise


def download_group_avatar(uid: str):
    url = "https://p.qlogo.cn/gh/{}/{}/".format(uid, uid)
    try:
        return sync_get_file(url)
    except Exception as e:
        logger.warning("Error occurs when downloading files: " + str(e))
        raise


async def download_voice(voice_url: str):
    origin_file, audio_file = None, None
    try:
        origin_file = await async_get_file(voice_url)
        silk_header = origin_file.read(10)
        origin_file.seek(0)
        if b"#!SILK_V3" in silk_header:
            with tempfile.NamedTemporaryFile() as pcm_file:
                # pilk aborts its whole process on a damaged file, so it gets one of its own.
                decode = "import sys, pilk; pilk.decode(*sys.argv[1:])"
                await asyncio.to_thread(
                    subprocess.run,
                    [sys.executable, "-c", decode, origin_file.name, pcm_file.name],
                    check=True,
                    timeout=_SILK_DECODE_SECONDS,
                )
                audio_file = tempfile.NamedTemporaryFile()
                audio_segment = await asyncio.to_thread(
                    pydub.AudioSegment.from_raw,
                    file=pcm_file,
                    sample_width=2,
                    frame_rate=24000,
                    channels=1,
                )
                await asyncio.to_thread(
                    audio_segment.export,
                    audio_file,
                    format="ogg",
                    codec="libopus",
                    parameters=["-vbr", "on"],
                )
        else:
            audio_file = origin_file
    except Exception as e:
        if origin_file:
            origin_file.close()
        if audio_file:
            audio_file.close()
        logger.warning("Error occurs when downloading files: " + without_rkey(e))
        raise
    return audio_file


def strf_time(seconds: int) -> str:
    """
    Convert seconds to human readable string format: 1d2h3m4s
    """

    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    text = ""
    text += f"{days}d" if days else ""
    text += f"{hours}h" if hours else ""
    text += f"{minutes}m" if minutes else ""
    text += f"{seconds}s" if seconds else ""
    return text
