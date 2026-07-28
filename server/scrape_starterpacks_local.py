#!/usr/bin/env python3
"""
Local Starter Pack Scraper for BlueSky Directory

This script processes locally saved HTML files from blueskydirectory.com
starter pack pages that have been sorted by "Uses" (popularity).
"""

import os
import sys
import glob
from bs4 import BeautifulSoup
from datetime import datetime, timezone
from urllib.parse import urljoin

# Add server directory to path so we can import database models
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from server.database import db, BaseModel
from scrape_blueskydirectory import DiscoveredContent, create_table


def extract_starter_packs_from_file(file_path):
    """Extract starter pack data from a local HTML file"""
    print(f"📄 Processing {os.path.basename(file_path)}...")
    
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            html_content = f.read()
        
        soup = BeautifulSoup(html_content, 'html.parser')
        starter_packs = []
        
        # Find table rows with starter pack data
        rows = soup.find_all('tr', {'data-flux-row': ''})
        print(f"   Found {len(rows)} table rows")
        
        for row in rows:
            try:
                # Get all table cells
                cells = row.find_all('td')
                if len(cells) < 5:  # Should have: avatar, name/desc, created, uses, size
                    continue
                
                # Cell 1: Avatar/Icon
                icon_url = None
                avatar_cell = cells[0]
                img_elem = avatar_cell.find('img')
                if img_elem and img_elem.get('src'):
                    icon_url = img_elem.get('src')
                    # Convert relative path - try to extract the actual image filename
                    if icon_url and icon_url.startswith('./'):
                        # Extract filename from path like "./page_01_files/bafkreia55vmmofsr7cnedgsmtz46w3r4z5dm2ekfflsyvoinvjoawenxku.jpg"
                        filename = icon_url.split('/')[-1]
                        if filename.startswith('bafkrei'):
                            # This is a Bluesky CDN hash, construct the proper URL
                            icon_url = f"https://cdn.bsky.app/img/avatar/plain/{filename}@jpeg"
                
                # Cell 2: Name and Description
                name_cell = cells[1]
                
                # Find the bsky.app link
                bsky_link = name_cell.find('a', {
                    'target': '_blank',
                    'href': lambda x: x and 'bsky.app' in x and 'starter-pack' in x
                })
                if not bsky_link:
                    continue
                
                bsky_url = bsky_link.get('href')
                
                # Get name from h2.font-bold
                name_elem = bsky_link.find('h2', class_='font-bold')
                if not name_elem:
                    continue
                
                name = name_elem.get_text(strip=True)
                if not name:
                    continue
                
                # Get description from p.text-xs
                description = None
                desc_elem = name_cell.find('p', class_='text-xs')
                if desc_elem:
                    description = desc_elem.get_text(strip=True)
                    # Remove the "#" link at the end if present
                    if description and description.endswith('#'):
                        description = description[:-1].strip()
                    # Clean up any extra whitespace
                    description = ' '.join(description.split()) if description else None
                
                # Cell 3: Created time (skip for now)
                # Cell 4: Uses count
                uses_count = None
                if len(cells) >= 4:
                    uses_text = cells[3].get_text(strip=True)
                    try:
                        uses_count = int(uses_text)
                    except (ValueError, TypeError):
                        uses_count = 0
                
                # Cell 5: Size (number of accounts)
                size = None
                if len(cells) >= 5:
                    size_text = cells[4].get_text(strip=True)
                    try:
                        size = int(size_text)
                    except (ValueError, TypeError):
                        size = 0
                
                starter_pack = {
                    'name': name,
                    'bsky_url': bsky_url,
                    'content_type': 'starter-pack',
                    'description': description,
                    'icon_url': icon_url,
                    'uses_count': uses_count,
                    'size': size
                }
                
                starter_packs.append(starter_pack)
                
            except Exception as e:
                print(f"⚠️ Error processing starter pack row: {e}")
                continue
        
        print(f"   ✅ Extracted {len(starter_packs)} starter packs")
        
        # Show first few for debugging
        for i, pack in enumerate(starter_packs[:3]):
            print(f"      {i+1}. {pack['name']} (Uses: {pack.get('uses_count', 'N/A')}, Size: {pack.get('size', 'N/A')})")
        
        return starter_packs
        
    except Exception as e:
        print(f"❌ Error processing file {file_path}: {e}")
        return []


def process_all_html_files():
    """Process all HTML files in the starter-packs directory"""
    # Get the directory path - go up one level from server directory to workspace root
    script_dir = os.path.dirname(os.path.abspath(__file__))
    workspace_root = os.path.dirname(script_dir)  # Go up from server/ to workspace root
    html_dir = os.path.join(workspace_root, 'example-to-scrape', 'starter-packs')
    
    if not os.path.exists(html_dir):
        print(f"❌ Directory not found: {html_dir}")
        return []
    
    # Find all HTML files
    html_files = []
    for ext in ['*.html', '*.htm']:
        html_files.extend(glob.glob(os.path.join(html_dir, ext)))
    
    # Sort files numerically by page number
    def get_page_number(filename):
        try:
            # Extract number from filename like "page_01.html"
            basename = os.path.basename(filename)
            if basename.startswith('page_'):
                num_str = basename.split('_')[1].split('.')[0]
                return int(num_str)
            return 999
        except:
            return 999
    
    html_files.sort(key=get_page_number)
    
    print(f"🔍 Found {len(html_files)} HTML files to process")
    print(f"📁 Directory: {html_dir}")
    
    all_starter_packs = []
    
    for file_path in html_files:
        file_starter_packs = extract_starter_packs_from_file(file_path)
        all_starter_packs.extend(file_starter_packs)
    
    print(f"🎉 Total starter packs extracted: {len(all_starter_packs)}")
    return all_starter_packs


def save_to_database(items):
    """Save starter packs to database"""
    if not items:
        print("📝 No items to save")
        return
    
    print(f"💾 Saving {len(items)} starter packs to database...")
    
    saved_count = 0
    updated_count = 0
    
    for item in items:
        try:
            # Check if this starter pack already exists
            existing = DiscoveredContent.select().where(
                DiscoveredContent.bsky_url == item['bsky_url']
            ).first()
            
            if existing:
                # Update existing record with new data
                existing.uses_count = item.get('uses_count')
                existing.size = item.get('size')
                existing.description = item.get('description')
                existing.icon_url = item.get('icon_url')
                existing.save()
                updated_count += 1
                print(f"🔄 Updated: {item['name']} (Uses: {item.get('uses_count', 'N/A')})")
            else:
                DiscoveredContent.create(**item)
                saved_count += 1
                print(f"✅ Saved: {item['name']} (Uses: {item.get('uses_count', 'N/A')})")
        
        except Exception as e:
            print(f"❌ Error saving {item.get('name', 'Unknown')}: {e}")
    
    print(f"🎉 Save summary: {saved_count} new, {updated_count} updated")


def main():
    """Main function"""
    print("🎯 BlueSky Directory Local Starter Pack Scraper")
    print("=" * 60)
    
    # Create database table
    if not create_table():
        print("❌ Failed to create database table")
        return
    
    # Process all local HTML files
    starter_packs = process_all_html_files()
    
    if not starter_packs:
        print("❌ No starter packs found")
        return
    
    # Save to database
    save_to_database(starter_packs)
    
    print("🏁 Local scraping completed!")
    
    # Show some statistics
    print("\n📊 Final Statistics:")
    total_uses = sum(pack.get('uses_count', 0) for pack in starter_packs)
    avg_uses = total_uses / len(starter_packs) if starter_packs else 0
    max_uses = max(pack.get('uses_count', 0) for pack in starter_packs) if starter_packs else 0
    
    print(f"   Total starter packs: {len(starter_packs)}")
    print(f"   Total uses: {total_uses:,}")
    print(f"   Average uses: {avg_uses:.1f}")
    print(f"   Max uses: {max_uses:,}")


if __name__ == "__main__":
    main() 