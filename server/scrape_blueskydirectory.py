#!/usr/bin/env python3
"""
Bluesky Directory Content Scraper

One-time script to scrape feeds, starter packs, and lists from blueskydirectory.com
Stores results in local database for search functionality.
"""

import requests
from bs4 import BeautifulSoup
import sys
import time
import os
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

# Add server directory to path so we can import database models
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from server.database import db, BaseModel
import peewee

class DiscoveredContent(BaseModel):
    """Model for scraped content from discovery sites"""
    name = peewee.CharField()
    bsky_url = peewee.CharField()
    content_type = peewee.CharField()  # 'feed', 'list', 'starter-pack'
    source = peewee.CharField(default='blueskydirectory')  # source site
    description = peewee.TextField(null=True)  # optional description
    icon_url = peewee.CharField(null=True)  # avatar/icon URL
    uses_count = peewee.IntegerField(null=True)  # popularity metric for starter packs
    size = peewee.IntegerField(null=True)  # number of accounts in starter pack
    created_at = peewee.DateTimeField(default=lambda: datetime.now(timezone.utc))

    class Meta:
        indexes = (
            (('name', 'content_type'), False),  # Index for search
        )

def create_table():
    """Create the discovered_content table if it doesn't exist"""
    try:
        db.create_tables([DiscoveredContent], safe=True)
        print("✅ Created DiscoveredContent table")
    except Exception as e:
        print(f"❌ Error creating table: {e}")
        return False
    return True

def scrape_feeds_paginated():
    """Scrape feeds from blueskydirectory.com with pagination"""
    all_items = []
    
    for page in range(1, 91):  # Pages 1-90 as requested
        url = f"https://blueskydirectory.com/feeds/all?q=&page={page}"
        print(f"🔍 Scraping feeds from page {page}/90")
        
        try:
            headers = {
                'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
            }
            response = requests.get(url, headers=headers, timeout=15)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.content, 'html.parser')
            
            # Find table rows with feed data
            rows = soup.find_all('tr', {'data-flux-row': ''})
            print(f"📋 Found {len(rows)} feed rows on page {page}")
            
            page_items = []
            for row in rows:
                try:
                    # Find the bsky.app link
                    bsky_link = row.find('a', {
                        'target': '_blank', 
                        'href': lambda x: x and 'bsky.app' in x
                    })
                    if not bsky_link:
                        continue
                    
                    bsky_url = bsky_link.get('href')
                    
                    # Get feed name from h2.font-bold within the link
                    name_elem = bsky_link.find('h2', class_='font-bold')
                    if not name_elem:
                        continue
                    
                    name = name_elem.get_text(strip=True)
                    if not name or len(name) < 1:
                        continue
                    
                    # Get description from p.text-xs
                    description = None
                    desc_elem = row.find('p', class_='text-xs')
                    if desc_elem:
                        description = desc_elem.get_text(strip=True)
                    
                    # Get icon from the avatar div
                    icon_url = None
                    avatar_div = row.find('div', {'data-flux-avatar': ''})
                    if avatar_div:
                        img_elem = avatar_div.find('img')
                        if img_elem and img_elem.get('src'):
                            icon_url = img_elem.get('src')
                            # Convert relative URLs to absolute
                            if icon_url and not icon_url.startswith('http'):
                                icon_url = urljoin(url, icon_url)
                    
                    page_items.append({
                        'name': name,
                        'bsky_url': bsky_url,
                        'content_type': 'feed',
                        'description': description,
                        'icon_url': icon_url
                    })
                    
                except Exception as e:
                    print(f"⚠️ Error processing row on page {page}: {e}")
                    continue
            
            print(f"✅ Successfully parsed {len(page_items)} feeds from page {page}")
            all_items.extend(page_items)
            
            # If we got fewer items than expected, we might have reached the end
            if len(page_items) == 0:
                print(f"🛑 No more feeds found, stopping at page {page}")
                break
            
            # Be nice to the server - pause between requests
            time.sleep(1)
            
        except requests.RequestException as e:
            print(f"❌ Error fetching page {page}: {e}")
            # Continue with next page instead of breaking
            continue
        except Exception as e:
            print(f"❌ Error parsing page {page}: {e}")
            continue
    
    return all_items

def scrape_lists_paginated():
    """Scrape lists from blueskydirectory.com with pagination"""
    all_items = []
    
    for page in range(1, 21):  # Start with fewer pages to test
        url = f"https://blueskydirectory.com/lists/all?q=&page={page}"
        print(f"🔍 Scraping lists from page {page}/20")
        
        try:
            headers = {
                'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
            }
            response = requests.get(url, headers=headers, timeout=15)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.content, 'html.parser')
            
            rows = soup.find_all('tr', {'data-flux-row': ''})
            print(f"📋 Found {len(rows)} list rows on page {page}")
            
            page_items = []
            for row in rows:
                try:
                    # Find the bsky.app link for lists
                    bsky_link = row.find('a', {
                        'target': '_blank', 
                        'href': lambda x: x and 'bsky.app' in x and 'lists' in x
                    })
                    if not bsky_link:
                        continue
                    
                    bsky_url = bsky_link.get('href')
                    
                    # Get name from h2.font-bold within the link
                    name_elem = bsky_link.find('h2', class_='font-bold')
                    if not name_elem:
                        continue
                    
                    name = name_elem.get_text(strip=True)
                    if not name or len(name) < 1:
                        continue
                    
                    # Get description from p.text-xs
                    description = None
                    desc_elem = row.find('p', class_='text-xs')
                    if desc_elem:
                        description = desc_elem.get_text(strip=True)
                    
                    # Get icon from the avatar div
                    icon_url = None
                    avatar_div = row.find('div', {'data-flux-avatar': ''})
                    if avatar_div:
                        img_elem = avatar_div.find('img')
                        if img_elem and img_elem.get('src'):
                            icon_url = img_elem.get('src')
                            # Convert relative URLs to absolute
                            if icon_url and not icon_url.startswith('http'):
                                icon_url = urljoin(url, icon_url)
                    
                    page_items.append({
                        'name': name,
                        'bsky_url': bsky_url,
                        'content_type': 'list',
                        'description': description,
                        'icon_url': icon_url
                    })
                    
                except Exception as e:
                    print(f"⚠️ Error processing list row on page {page}: {e}")
                    continue
            
            print(f"✅ Successfully parsed {len(page_items)} lists from page {page}")
            all_items.extend(page_items)
            
            if len(page_items) == 0:
                print(f"🛑 No more lists found, stopping at page {page}")
                break
            
            time.sleep(1)
            
        except requests.RequestException as e:
            print(f"❌ Error fetching list page {page}: {e}")
            continue
        except Exception as e:
            print(f"❌ Error parsing list page {page}: {e}")
            continue
    
    return all_items



def save_to_database(items):
    """Save scraped items to database"""
    if not items:
        print("📭 No items to save")
        return
    
    print(f"💾 Saving {len(items)} items to database...")
    
    saved_count = 0
    duplicate_count = 0
    
    for item in items:
        try:
            # Check if item already exists (by bsky_url for uniqueness)
            existing = DiscoveredContent.select().where(
                DiscoveredContent.bsky_url == item['bsky_url']
            ).first()
            
            if existing:
                duplicate_count += 1
                continue
            
            # Create new record
            DiscoveredContent.create(**item)
            saved_count += 1
            
        except Exception as e:
            print(f"⚠️ Error saving item '{item['name']}': {e}")
    
    print(f"✅ Saved {saved_count} new items")
    if duplicate_count > 0:
        print(f"⏭️ Skipped {duplicate_count} duplicates")

def main():
    """Main scraping function"""
    print("🚀 Starting Bluesky Directory scraper v2...")
    print("📊 Target: blueskydirectory.com (feeds, lists)")
    print("🎯 Using correct HTML selectors and pagination")
    print("📋 Extracting: icon, name, description, link")
    
    # Create database table
    if not create_table():
        sys.exit(1)
    
    all_items = []
    
    # Scrape each content type with pagination
    scrapers = [
        ('feeds (90 pages)', scrape_feeds_paginated),
        ('lists (20 pages)', scrape_lists_paginated)
    ]
    
    for content_description, scraper_func in scrapers:
        print(f"\n--- Scraping {content_description} ---")
        items = scraper_func()
        all_items.extend(items)
        
        # Brief pause between different content types
        time.sleep(3)
    
    # Save all items to database
    print(f"\n--- Database Storage ---")
    save_to_database(all_items)
    
    # Summary
    print(f"\n🎉 Scraping complete!")
    print(f"📈 Total items found: {len(all_items)}")
    
    # Show breakdown by type
    type_counts = {}
    for item in all_items:
        content_type = item['content_type']
        type_counts[content_type] = type_counts.get(content_type, 0) + 1
    
    for content_type, count in type_counts.items():
        print(f"   - {content_type}s: {count}")

if __name__ == "__main__":
    main() 