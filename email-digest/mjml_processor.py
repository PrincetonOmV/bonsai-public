"""
MJML -> HTML email renderer for per-feed digests.
"""

import mjml
import html as html_lib
from typing import Dict
from datetime import datetime
from urllib.parse import urlparse, quote as url_quote
import pytz
import config
import logging

logger = logging.getLogger(__name__)


HEADER_LABEL = 'Your Feed Digest'
MANAGE_LABEL = 'Manage Feed'
UNSUBSCRIBE_LABEL = 'Unsubscribe'


def _attr(value) -> str:
    return html_lib.escape(str(value or ''), quote=True)


def _uri_to_bsky_url(uri: str, author_handle: str = '') -> str:
    if not uri:
        return ''
    parts = uri.replace('at://', '').split('/')
    if len(parts) >= 3:
        did = parts[0]
        rkey = parts[2]
        profile = author_handle or did
        return f'https://bsky.app/profile/{profile}/post/{rkey}'
    return ''


def _format_date(date_str: str) -> str:
    if not date_str:
        return ''
    try:
        from dateutil import parser as dateutil_parser
        dt = dateutil_parser.parse(date_str)
        now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
        diff = now - dt
        if diff.total_seconds() < 3600:
            return f'{max(1, int(diff.total_seconds() / 60))}m'
        if diff.total_seconds() < 86400:
            return f'{int(diff.total_seconds() / 3600)}h'
        if diff.days < 7:
            return f'{diff.days}d'
        return dt.strftime('%b %d')
    except Exception:
        return date_str[:10] if date_str else ''


class MJMLProcessor:
    def __init__(self, template_file: str = None):
        import os
        if template_file is None:
            current_dir = os.path.dirname(os.path.abspath(__file__))
            template_file = os.path.join(current_dir, "email.mjml")
        self.template_file = template_file
        self.template_content = self._load_template()

    def _load_template(self) -> str:
        with open(self.template_file, 'r', encoding='utf-8') as f:
            return f.read()

    def _palette(self) -> Dict[str, str]:
        return {'bg': '#f0f2f5', 'surface': '#ffffff', 'text': '#0f1419',
                'muted': '#536471', 'accent': '#4A90D9', 'border': '#eff3f4'}

    def _font_px(self, base: int) -> int:
        return base

    def _get_stats(self, post):
        stats = post.get('stats', {})
        return {
            'likes': int(stats.get('likes', 0) or post.get('like_count', 0) or 0),
            'reposts': int(stats.get('reposts', 0) or post.get('repost_count', 0) or 0),
            'replies': int(stats.get('replies', 0) or post.get('reply_count', 0) or 0),
        }

    def _get_post_url(self, post):
        url = post.get('url', '')
        if url:
            return url
        return _uri_to_bsky_url(post.get('uri', ''), post.get('author', {}).get('handle', ''))

    def _images_html(self, images):
        if not images:
            return ""
        images = images[:4]
        n = len(images)
        s = 'width:100%;border-radius:10px;display:block;object-fit:cover;'
        alt = ''
        if n == 1:
            image_url = _attr(images[0])
            return f'<a href="{image_url}" target="_blank" style="display:block;margin:10px 0 4px;"><img src="{image_url}" alt="{alt}" style="{s}max-height:320px;"></a>'
        html = '<table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:10px 0 4px;"><tr>'
        for i, img in enumerate(images[:2]):
            p = "0 2px 0 0" if i == 0 else "0 0 0 2px"
            image_url = _attr(img)
            html += f'<td width="50%" style="padding:{p};"><a href="{image_url}" target="_blank"><img src="{image_url}" alt="" style="{s}max-height:180px;"></a></td>'
        html += '</tr>'
        if n > 2:
            html += '<tr>'
            for i, img in enumerate(images[2:]):
                p = "4px 2px 0 0" if i == 0 else "4px 0 0 2px"
                image_url = _attr(img)
                html += f'<td width="50%" style="padding:{p};"><a href="{image_url}" target="_blank"><img src="{image_url}" alt="" style="{s}max-height:180px;"></a></td>'
            if n == 3:
                html += '<td width="50%"></td>'
            html += '</tr>'
        html += '</table>'
        return html

    _ICON_HEART = 'icon-heart.png'
    _ICON_REPOST = 'icon-repost.png'
    _ICON_COMMENT = 'icon-comment.png'

    def _icon_url(self, filename):
        base = (
            getattr(self, '_asset_base_url', None)
            or getattr(config, 'BONSAI_API_URL', '')
            or 'https://getbonsai.org'
        ).rstrip('/')
        return f'{base}/{filename}'

    def _stat_icon(self, icon_file, alt):
        url = self._icon_url(icon_file)
        return f'<img src="{_attr(url)}" width="14" height="14" alt="{_attr(alt)}" style="display:inline-block;vertical-align:middle;margin-right:3px;border:0;" />'

    def _stats_html(self, stats, post_url=''):
        pal = self._palette()
        parts = (
            f'<span class="stat">{self._stat_icon(self._ICON_HEART, "likes")}<span style="vertical-align:middle;">{stats["likes"]}</span></span>'
            f'<span class="stat">{self._stat_icon(self._ICON_REPOST, "reposts")}<span style="vertical-align:middle;">{stats["reposts"]}</span></span>'
            f'<span class="stat">{self._stat_icon(self._ICON_COMMENT, "replies")}<span style="vertical-align:middle;">{stats["replies"]}</span></span>'
        )
        border = f'2px solid {pal["border"]}'
        if post_url:
            return f'<a href="{_attr(post_url)}" style="text-decoration:none;display:block;margin-top:10px;padding-top:10px;border-top:{border};">{parts}</a>'
        return f'<div style="margin-top:10px;padding-top:10px;border-top:{border};">{parts}</div>'

    def _repost_html(self, post):
        repost = post.get('repost')
        if not repost:
            return ''
        name = html_lib.escape(post.get('author', {}).get('display_name', post.get('author', {}).get('handle', 'Someone')))
        return f'<div style="font-size:12px;color:#536471;margin-bottom:6px;">\U0001f501 {name} reposted</div>'

    def _video_html(self, videos, post_url=''):
        if not videos:
            return ""
        link = post_url or "https://bsky.app"
        return f'<a href="{_attr(link)}" target="_blank" style="display:block;text-decoration:none;background:#f7f9f9;border-radius:12px;padding:24px;text-align:center;margin:10px 0 4px;border:1px solid #eff3f4;"><div style="font-size:32px;margin-bottom:4px;">&#9654;</div><div style="font-size:13px;color:#536471;">Tap to watch</div></a>'

    def _quote_html(self, embed):
        if not embed or embed.get('type') != 'post':
            return ""
        if embed.get('blocked') or embed.get('not_found'):
            return '<div style="padding:12px;background:#f7f9f9;border:1px solid #eff3f4;border-radius:12px;margin:10px 0 4px;font-size:13px;color:#536471;font-style:italic;">Quoted post unavailable</div>'
        author = embed.get('author', {})
        name = html_lib.escape(author.get('display_name', author.get('handle', 'Unknown')))
        handle = html_lib.escape(author.get('handle', ''))
        text = html_lib.escape(embed.get('text', '')[:280])
        url = embed.get('url', '') or _uri_to_bsky_url(embed.get('uri', ''), handle) or 'https://bsky.app'
        av = ''
        if author.get('avatar'):
            av = f'<img src="{_attr(author["avatar"])}" alt="" style="width:20px;height:20px;border-radius:50%;margin-right:6px;vertical-align:middle;">'
        media = self._images_html(embed.get('images', [])[:2])
        media += self._images_html(embed.get('gifs', [])[:2])
        media += self._video_html(embed.get('videos', []), url)
        return f'<a href="{_attr(url)}" target="_blank" style="display:block;text-decoration:none;color:inherit;"><div style="padding:12px;background:#f7f9f9;border:1px solid #eff3f4;border-radius:12px;margin:10px 0 4px;"><div style="margin-bottom:4px;">{av}<span style="font-weight:700;font-size:13px;color:#0f1419;">{name}</span> <span style="font-size:12px;color:#536471;">@{handle}</span></div><div style="font-size:14px;color:#0f1419;line-height:1.4;">{text}</div>{media}</div></a>'

    def _external_html(self, embed):
        if not embed:
            return ""
        url = embed.get('url', '')
        if not url:
            return ""
        title = html_lib.escape(embed.get('title', ''))
        desc = html_lib.escape(embed.get('description', '')[:120])
        thumb = embed.get('thumb', '')
        if any(g in url.lower() for g in ['tenor.com', 'giphy.com']) and thumb:
            return f'<a href="{_attr(url)}" target="_blank" style="display:block;margin:10px 0 4px;"><img src="{_attr(thumb)}" alt="" style="width:100%;border-radius:12px;display:block;max-height:220px;object-fit:cover;"></a>'
        th = f'<img src="{_attr(thumb)}" alt="" style="width:100%;display:block;max-height:160px;object-fit:cover;border-radius:12px 12px 0 0;">' if thumb else ''
        ti = f'<div style="font-weight:600;font-size:13px;color:#0f1419;margin-bottom:2px;">{title}</div>' if title else ''
        de = f'<div style="font-size:12px;color:#536471;line-height:1.4;">{desc}</div>' if desc else ''
        domain = ''
        try:
            domain = urlparse(url).netloc
        except Exception:
            pass
        do = f'<div style="font-size:11px;color:#536471;margin-top:2px;">{html_lib.escape(domain)}</div>' if domain else ''
        return f'<a href="{_attr(url)}" target="_blank" style="display:block;text-decoration:none;color:inherit;"><div style="border:1px solid #eff3f4;border-radius:12px;margin:10px 0 4px;overflow:hidden;">{th}<div style="padding:10px 12px;">{ti}{de}{do}</div></div></a>'

    def _embed_html(self, post):
        embed = post.get('embed')
        if not embed:
            return ""
        t = embed.get('type', '')
        url = self._get_post_url(post)
        if t == 'post':
            return self._quote_html(embed)
        if t == 'external':
            return self._external_html(embed)
        if t == 'video':
            return self._video_html([embed.get('url', '')], url)
        if t == 'images':
            r = ''
            if embed.get('images'):
                r += self._images_html(embed['images'][:4])
            if embed.get('gifs'):
                r += self._images_html(embed['gifs'][:2])
            if embed.get('videos'):
                r += self._video_html(embed['videos'], url)
            return r
        if t == 'recordWithMedia':
            r = ''
            media = embed.get('media', {})
            if media.get('type') == 'images':
                r += self._images_html(media.get('images', [])[:4])
                r += self._images_html(media.get('gifs', [])[:2])
            elif media.get('type') == 'external':
                r += self._external_html(media)
            rec = embed.get('record', {})
            if rec:
                rc = dict(rec)
                rc.setdefault('type', 'post')
                r += self._quote_html(rc)
            return r
        return ""

    def _category_badges(self, post):
        category_raw = post.get('_category', '')
        if not category_raw or category_raw == 'General':
            return ''
        category_colors = {
            'Tech': ('#e8f4fd', '#1a73e8'), 'AI': ('#e8f4fd', '#1a73e8'), 'Science': ('#e8f4fd', '#1a73e8'),
            'Art': ('#fce8f4', '#c2185b'), 'Music': ('#fce8f4', '#c2185b'),
            'Politics': ('#fff3e0', '#e65100'), 'News': ('#fff3e0', '#e65100'),
            'Humor': ('#fff8e1', '#f9a825'), 'Sports': ('#e8f5e9', '#2e7d32'),
            'Gaming': ('#ede7f6', '#5e35b1'), 'Finance': ('#e0f2f1', '#00695c'),
            'Food': ('#fbe9e7', '#bf360c'),
        }
        labels = [label.strip() for label in category_raw.split(',') if label.strip() and label.strip() != 'General']
        badges = []
        for label in labels[:3]:
            bg, fg = category_colors.get(label, ('#f0f2f5', '#536471'))
            badges.append(
                f'<span style="display:inline-block;background:{bg};color:{fg};font-size:11px;font-weight:600;padding:2px 10px;border-radius:10px;">{html_lib.escape(label)}</span>'
            )
        if not badges:
            return ''
        return '<div style="margin-top:8px;">' + '&nbsp;'.join(badges) + '</div>'

    def _feedback_html(self, post, api_base_url, digest_token):
        if not api_base_url or not digest_token:
            return ''
        post_uri = post.get('uri', '')
        eu = url_quote(post_uri, safe='') if post_uri else ''

        def link(action, label, color='#4A90D9'):
            key = f'_token_{action}'
            token = post.get(key) or post.get(
                '_less_token' if 'less' in action or 'not_interested' in action or 'wrong' in action else '_more_token',
                '',
            )
            if not token:
                return ''
            fu = f"{api_base_url}/api/email-feedback/{token}?action={action}&post={eu}&digest={digest_token}"
            return f'<a href="{_attr(fu)}" style="color:{color};display:inline-block;padding:5px 12px;border:1px solid #cfd9de;border-radius:16px;font-size:12px;font-weight:600;text-decoration:none;margin:2px 4px 2px 0;">{html_lib.escape(label)}</a>'

        buttons_html = ''.join([
            link('more_topic', 'More like this'),
            link('less_topic', 'Less like this', '#8a8a8a'),
            link('more_author', 'More from author'),
            link('less_author', 'Fewer from author', '#8a8a8a'),
        ])

        return f'<div style="margin-top:10px;">{buttons_html}</div>'

    def _post_card(self, post, api_base_url=None, digest_token=None):
        pal = self._palette()
        post_url = self._get_post_url(post)

        repost = post.get('repost')
        if repost:
            da = repost.get('author', post.get('author', {}))
            dt_text = repost.get('text', '') or ''
            di = repost.get('images', [])
            if repost.get('gifs') and not post.get('gifs'):
                post['gifs'] = repost['gifs']
            if repost.get('videos') and not post.get('videos'):
                post['videos'] = repost['videos']
            if repost.get('embed') and not post.get('embed'):
                post['embed'] = repost['embed']
        else:
            da = post.get('author', {})
            dt_text = post.get('text', '') or ''
            di = post.get('images', [])

        dn = html_lib.escape(da.get('display_name', 'Unknown'))
        raw_handle = da.get('handle', '')
        dh = html_lib.escape(raw_handle)
        profile_url = _attr(f'https://bsky.app/profile/{raw_handle}')
        raw_date = post.get('created_at', post.get('created_at_formatted', ''))
        date_str = _format_date(raw_date) if raw_date else ''

        if not da.get('avatar'):
            avatar = f'<a href="{profile_url}" style="display:inline-block;"><div style="width:40px;height:40px;border-radius:50%;background:linear-gradient(135deg,#4A90D9,#1d6ec1);display:inline-block;vertical-align:top;"></div></a>'
        else:
            avatar = f'<a href="{profile_url}" style="display:inline-block;"><img src="{_attr(da["avatar"])}" alt="" style="width:40px;height:40px;border-radius:50%;vertical-align:top;"></a>'

        stats = self._get_stats(post)
        category_badge = self._category_badges(post)
        feedback = self._feedback_html(post, api_base_url, digest_token)
        fs = self._font_px(15)

        content = (
            f'{self._repost_html(post)}'
            f'<table cellpadding="0" cellspacing="0" border="0" width="100%"><tr>'
            f'<td width="52" valign="top" style="padding-right:12px;">{avatar}</td>'
            f'<td valign="top">'
            f'<div style="font-weight:700;font-size:{fs}px;color:{pal["text"]};line-height:1.2;">'
            f'<a style="text-decoration:none;color:{pal["text"]};pointer-events:none;">{dn}</a></div>'
            f'<div style="font-size:13px;color:{pal["muted"]};">'
            f'<a style="text-decoration:none;color:{pal["muted"]};pointer-events:none;">@{dh}</a> &middot; '
            f'<a href="{_attr(post_url)}" style="text-decoration:none;color:{pal["muted"]};">{html_lib.escape(date_str)}</a></div>'
            f'</td></tr></table>{category_badge}'
            f'<a href="{_attr(post_url)}" style="text-decoration:none;color:inherit;display:block;">'
            f'<div class="post-text" style="font-size:{fs}px;line-height:1.5;color:{pal["text"]};margin:10px 0 0;word-wrap:break-word;white-space:pre-wrap;">'
            f'{html_lib.escape(dt_text.strip())}</div></a>'
            f'{self._images_html(di)}'
            f'{self._images_html(post.get("gifs", [])[:2])}'
            f'{self._video_html(post.get("videos", []), post_url)}'
            f'{self._embed_html(post)}'
            f'{self._stats_html(stats, post_url)}'
            f'{feedback}'
        )
        return f'<tr><td style="padding:0 0 8px 0;"><div style="background:{pal["surface"]};border-radius:12px;padding:16px 20px;">{content}</div></td></tr>'

    def _section_header(self, name):
        pal = self._palette()
        return (
            f'<tr><td style="padding:16px 0 8px 0;">'
            f'<div style="font-size:{self._font_px(13)}px;font-weight:700;color:{pal["muted"]};'
            f'text-transform:uppercase;letter-spacing:1px;padding-left:4px;">'
            f'{html_lib.escape(name)}</div></td></tr>'
        )

    def generate_email_html(self, posts, author_name, api_base_url=None,
                            digest_token=None, feed_summary=None, categorized_posts=None):
        if not api_base_url:
            api_base_url = getattr(config, 'BONSAI_API_URL', '') or 'https://getbonsai.org'
        self._asset_base_url = api_base_url

        manage_feed_url = getattr(config, 'MANAGE_FEED_URL', None) or api_base_url
        unsubscribe_url = f"{api_base_url}/api/user/email-digest/unsubscribe/{digest_token}" if digest_token else manage_feed_url

        pal = self._palette()
        render_groups = {
            section: list(items)
            for section, items in (categorized_posts or {'': posts}).items()
        }

        def build_posts_html(groups):
            rows = ''
            for section_name, items in groups.items():
                if not items:
                    continue
                if section_name:
                    rows += self._section_header(section_name)
                rows += ''.join(
                    self._post_card(p, api_base_url=api_base_url, digest_token=digest_token)
                    for p in items
                )
            return f'''
<mj-section background-color="transparent" padding="8px 16px 0">
  <mj-column>
    <mj-text padding="0">
      <table width="100%" cellpadding="0" cellspacing="0" border="0">{rows}</table>
    </mj-text>
  </mj-column>
</mj-section>
'''

        posts_html = build_posts_html(render_groups)

        edt = pytz.timezone('US/Eastern')
        current_date = datetime.now(edt).strftime('%B %d, %Y')

        summary_html = ''
        if feed_summary:
            summary_html = f'''
<mj-section background-color="transparent" padding="0 16px 8px">
  <mj-column>
    <mj-text padding="0">
      <div style="background:{pal["surface"]};border-radius:12px;padding:14px 20px;text-align:center;">
        <div style="font-size:{self._font_px(14)}px;color:{pal["muted"]};line-height:1.5;font-style:italic;">
          {html_lib.escape(feed_summary)}
        </div>
      </div>
    </mj-text>
  </mj-column>
</mj-section>
'''

        def render():
            return self.template_content.format(
                author_name=html_lib.escape(author_name),
                date=current_date,
                posts_html=posts_html,
                feed_summary=summary_html,
                manage_feed_url=manage_feed_url,
                unsubscribe_url=unsubscribe_url,
                header_label=HEADER_LABEL,
                manage_label=MANAGE_LABEL,
                unsubscribe_label=UNSUBSCRIBE_LABEL,
                lang='en',
                bg_color=pal['bg'],
                text_color=pal['text'],
                muted_color=pal['muted'],
                accent_color=pal['accent'],
                surface_color=pal['surface'],
                base_font_size=self._font_px(15),
                header_font_size=self._font_px(20),
            )

        html_content = render()
        result = mjml.mjml_to_html(html_content)
        html_output = result.html

        GMAIL_CLIP_LIMIT_KB = 95
        size_kb = len(html_output.encode('utf-8')) / 1024
        total = sum(len(items) for items in render_groups.values())
        while size_kb > GMAIL_CLIP_LIMIT_KB and total > 5:
            trimmed = False
            for section_name in reversed(list(render_groups.keys())):
                if render_groups[section_name]:
                    render_groups[section_name] = render_groups[section_name][:-1]
                    trimmed = True
                    break
            if not trimmed:
                break
            total = sum(len(items) for items in render_groups.values())
            posts_html = build_posts_html(render_groups)
            result = mjml.mjml_to_html(render())
            html_output = result.html
            size_kb = len(html_output.encode('utf-8')) / 1024

        return html_output
