# utils/consts.py

# 支持的图片扩展名
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")

# Byte size and SHA-256 of the Kmoe end card verified in the source EPUBs.
KMOE_END_CARD = (86934, "cdc4a0dd92011239fc9d9c5e83667de2fa1722c73f265865760b09f8c3e2d1a9")

# HTML / 尾页 / 广告关键字
BAD_KEYWORDS_COMMON = {
    "createby",
    "createinfo",
    "endinfo",
    "theendinfo",
    "mox",
    "kox",
    "wnacg",
    "18comic",
    "manhuagui",
}

BAD_KEYWORDS_HTML_EXTRA = {
    "powered",
    "dmzj",
    "mhx12",
}

BAD_KEYWORDS_CONTENT_EXTRA = {
    "mox.moe",
    "koz",
    "mhx12.com",
    "最新地址",
    "最新域名",
    "收藏本站",
    "加入书签",
    "在线阅读",
    "版权归原作者所有",
}

TAIL_AD_KEYWORDS = [
    "mox",
    "kox",
    "18comic",
    "wnacg",
    "manhuagui",
    "koz",
    "最新地址",
    "最新域名",
    "收藏本站",
    "加入书签",
    "在线阅读",
    "在線閱讀",
    "版权归原作者所有",
    "版權歸原作者所有",
]

SPECIAL_KEYWORDS = [
    "原画集", "原畫集", "頁集", "设定集", "設定集", "公式书", "公式書",
    "短篇集", "画集", "畫集", "画册", "畫冊", "插画集", "插畫集",
    "黑板报", "黑板報", "after10days", "番外", "外传", "外傳", "特典",
    "附录", "附錄", "短篇", "特別篇", "特别篇", "特刊", "秘笈", "秘籍",
    "内幕集锦", "內幕集錦", "人物特写", "人物特寫", "秘密章节", "秘密章節",
    "元素分析", "名言集", "纪念", "紀念",
]

VOL_PATTERN_LIST = (
    r'第\s*(\d+(?:[.．]\d+)?)\s*[卷期冊册]',  # 第01卷 / 第10.5册
    r'[卷期][_\-\s]*(\d+(?:[.．]\d+)?)',     # 卷01 / 卷10.5
    r'(\d{1,4}(?:[.．]\d+)?)\s*期',           # 01期 / 10.5期
    r'^\s*(\d{1,4}(?:[.．]\d+)?)(?=[^\d.．]|$)',  # 001xxx / 10.5外傳
    r'(?<![a-z])v(?:ol(?:ume)?)?[._\-\s]*(\d+(?:[.．]\d+)?)(?![\d.．])',
    r'(\d+(?:[.．]\d+)?)$',
)


# 拆页/旋转相关
ROTATE_VERTICAL_SPLIT_PAGE = True
ROTATE_DEGREE = -90
ENABLE_SPLIT_WIDE = True
